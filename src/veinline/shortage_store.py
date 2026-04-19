"""Persistence for shortage assessments, actions, communications.

An assessment row freezes the cell inputs and the levels hysteresis
decided; cover, gaps, and direction derive live. The previous
level is never supplied by the caller: it is the latest assessment
of the same cell, so the hysteresis chain cannot be forged, and an
assessment dated before it is refused. Actions must belong to the
level's playbook; hospital-facing actions are the communication
log. Every write carries actor and audit in one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.failures import block
from veinline.records import from_rows
from veinline.repository import Repository
from veinline.shortage import (
    ActionKind,
    AlertLevel,
    CellStanding,
    ShortageAction,
    ShortageAssessment,
    TransferPlan,
    judge_assessment,
    missing_actions,
    plan_transfer,
    prescribed_kinds,
    standing,
    validate_action,
)
from veinline.validation import validate_page


@dataclass(frozen=True)
class RecordedAction:
    """A stored action beside its cell standing and remaining steps."""

    action: ShortageAction
    cell: CellStanding
    missing_after: tuple[ActionKind, ...]


@dataclass(frozen=True)
class ComponentStanding:
    """Current cells of one component rolled up for the summary."""

    component_type: ComponentType
    cells: int
    worst_level: AlertLevel
    available_units: int
    daily_use: Fraction
    units_to_green: int


@dataclass(frozen=True)
class ShortageSummary:
    """Current standing: latest assessment per cell, worst first."""

    cells: tuple[CellStanding, ...]  # one page of current cells
    total_cells: int
    green_cells: int
    amber_cells: int
    red_cells: int
    worst_level: AlertLevel | None
    available_units: int
    daily_use: Fraction
    units_to_green: int
    by_component: tuple[ComponentStanding, ...]
    unacknowledged_communications: int
    incomplete_cells: int  # alerting cells missing prescribed actions

    @property
    def alerting(self) -> bool:
        return self.amber_cells + self.red_cells > 0


# Optional summary/listing filters, spelled once for every query.
SiteFilter = str | None
ComponentFilter = ComponentType | None
GroupFilter = BloodGroup | None


class ShortageStore(Repository):
    """Shortage assessments and playbook actions over a shared store."""

    def record_assessment(self, assessment_id: str, site_name: str, *,
                          component_type: ComponentType, blood_group: BloodGroup,
                          available_units: int, daily_use: Fraction,
                          at: datetime, notes: str = "", actor: str) -> CellStanding:
        """Record one cell judgement, hysteresis chained, audited."""
        with self._write(actor, at) as recorder:
            self._require_new("shortage_assessments", assessment_id.strip(),
                              "duplicate_assessment")
            previous = self._latest(site_name.strip(), component_type, blood_group)
            if previous is not None and at < previous.recorded_at:
                block(f"assessment at {at.isoformat()} predates the cell's latest "
                      f"{previous.assessment_id} at {previous.recorded_at.isoformat()}",
                      "assessment_out_of_order")
            record = judge_assessment(
                assessment_id, site_name, component_type=component_type,
                blood_group=blood_group, available_units=available_units,
                daily_use=daily_use,
                previous=previous.level if previous is not None else None,
                recorded_at=at, actor=recorder, notes=notes)
            cover = standing(record).cover
            self._insert("shortage_assessments", record)
            result = standing(record)
            detail = (f"{record.site_name} {component_type.value} {blood_group.value}"
                      f" cover {cover} raw {record.raw_level.value}"
                      f" level {record.level.value} direction {result.direction}"
                      f" units_to_green {result.units_to_green}")
            self._audit_event(recorder, "shortage.assessment",
                              record.assessment_id, detail)
        return result

    def _latest(self, site_name: str, component_type: ComponentType,
                blood_group: BloodGroup) -> ShortageAssessment | None:
        rows = self._query(
            "SELECT * FROM shortage_assessments WHERE site_name = ?"
            " AND component_type = ? AND blood_group = ?"
            " ORDER BY recorded_at DESC, rowid DESC LIMIT 1",
            (site_name, component_type.value, blood_group.value))
        return from_rows(ShortageAssessment, rows)[0] if rows else None

    def get_assessment(self, assessment_id: str) -> ShortageAssessment:
        return self._get("shortage_assessments", assessment_id.strip(),
                         "assessment_not_found", ShortageAssessment)

    def standing_of(self, assessment_id: str) -> CellStanding:
        return standing(self.get_assessment(assessment_id))

    def list_assessments(self, *, site_name: SiteFilter = None,
                         component_type: ComponentFilter = None,
                         blood_group: GroupFilter = None,
                         level: AlertLevel | None = None, limit: int = 100,
                         offset: int = 0) -> tuple[CellStanding, ...]:
        records = self._page(
            "shortage_assessments",
            {"site_name": site_name, "component_type": component_type,
             "blood_group": blood_group, "level": level},
            "recorded_at, assessment_id", ShortageAssessment,
            limit=limit, offset=offset)
        return tuple(standing(record) for record in records)

    def current_cells(self, *, site_name: SiteFilter = None,
                      component_type: ComponentFilter = None,
                      blood_group: GroupFilter = None) -> tuple[CellStanding, ...]:
        """Latest assessment per cell, worst level then thinnest cover."""
        rows = self._query(
            "SELECT * FROM shortage_assessments ORDER BY recorded_at, rowid")
        latest: dict[tuple[str, str, str], ShortageAssessment] = {}
        for record in from_rows(ShortageAssessment, rows):
            if site_name is not None and record.site_name != site_name:
                continue
            if component_type is not None and record.component_type is not component_type:
                continue
            if blood_group is not None and record.blood_group is not blood_group:
                continue
            key = (record.site_name, record.component_type.value, record.blood_group.value)
            latest[key] = record
        cells = [standing(record) for record in latest.values()]

        def worst_first(cell: CellStanding) -> tuple[int, bool, Fraction, str]:
            record = cell.record
            identity = (f"{record.site_name}|{record.component_type.value}"
                        f"|{record.blood_group.value}")
            return (-cell.level.severity, cell.cover is None,
                    cell.cover or Fraction(0), identity)

        return tuple(sorted(cells, key=worst_first))

    def record_action(self, action: ShortageAction, *, at: datetime,
                      actor: str) -> RecordedAction:
        """Record one prescribed playbook action, audited.

        An action outside the assessment level's playbook is a
        conflict, not a note: a green cell cannot log an elective
        deferral and a red cell cannot log a stand-down.
        """
        with self._write(actor, at) as recorder:
            checked = validate_action(replace(action, recorded_at=at, actor=recorder))
            self._require_new("shortage_actions", checked.action_id, "duplicate_action")
            cell = self.standing_of(checked.assessment_id)
            if checked.kind not in prescribed_kinds(cell.level):
                block(f"{checked.kind.value} is not in the {cell.level.value} playbook "
                      f"for assessment {checked.assessment_id}",
                      "action_not_in_playbook")
            self._insert("shortage_actions", checked)
            detail = (f"assessment {checked.assessment_id} level {cell.level.value}"
                      f" kind {checked.kind.value} units {checked.units}")
            if checked.kind.is_communication:
                detail += (f" hospital {checked.hospital_name} via {checked.channel}"
                           f" acknowledged {checked.acknowledged}")
            self._audit_event(recorder, "shortage.action", checked.action_id, detail)
            recorded = tuple(item.kind for item in self.list_actions(checked.assessment_id))
        return RecordedAction(checked, cell, missing_actions(cell.level, recorded))

    def list_actions(self, assessment_id: str, *, limit: int = 100,
                     offset: int = 0) -> tuple[ShortageAction, ...]:
        self.get_assessment(assessment_id)
        return self._page("shortage_actions", {"assessment_id": assessment_id.strip()},
                          "recorded_at, action_id", ShortageAction,
                          limit=limit, offset=offset)

    def communications(self, assessment_id: str) -> tuple[ShortageAction, ...]:
        """The hospital communication log for one assessment."""
        return tuple(action for action in self.list_actions(assessment_id, limit=1000)
                     if action.kind.is_communication)

    def transfer_plan_for(self, assessment_id: str) -> TransferPlan:
        """Transfer plan from current donor cells at other sites."""
        cell = self.standing_of(assessment_id)
        donors = self.current_cells(component_type=cell.record.component_type)
        return plan_transfer(cell, donors)

    def missing_for(self, assessment_id: str) -> tuple[ActionKind, ...]:
        cell = self.standing_of(assessment_id)
        recorded = tuple(a.kind for a in self.list_actions(assessment_id, limit=1000))
        return missing_actions(cell.level, recorded)

    def _incomplete_cells(self, cells: tuple[CellStanding, ...]) -> int:
        """Alerting current cells whose playbook is not fully recorded.

        One grouped query over the current assessments, judged
        against each level's prescribed kinds; a green cell is
        never incomplete, because stand-down is its whole playbook
        only after an alert and routine stocktake is daily work.
        """
        alerting = [cell for cell in cells if cell.level.alerting]
        if not alerting:
            return 0
        marks = ", ".join("?" for _ in alerting)
        rows = self._query(
            f"SELECT assessment_id, kind FROM shortage_actions"
            f" WHERE assessment_id IN ({marks})",
            tuple(cell.record.assessment_id for cell in alerting))
        recorded: dict[str, set[str]] = {}
        for row in rows:
            recorded.setdefault(str(row["assessment_id"]), set()).add(str(row["kind"]))
        return sum(
            1 for cell in alerting
            if {kind.value for kind in prescribed_kinds(cell.level)}
            - recorded.get(cell.record.assessment_id, set()))

    def summary(self, *, site_name: SiteFilter = None,
                component_type: ComponentFilter = None,
                blood_group: GroupFilter = None,
                level: AlertLevel | None = None, limit: int = 100,
                offset: int = 0) -> ShortageSummary:
        """Aggregate current cells; paging bounds only the cell list."""
        validate_page(limit, offset)
        cells = self.current_cells(site_name=site_name, component_type=component_type,
                                   blood_group=blood_group)
        if level is not None:
            cells = tuple(cell for cell in cells if cell.level is level)
        counts = {level: sum(1 for c in cells if c.level is level) for level in AlertLevel}
        by_component = tuple(
            _component_rollup(cells, component) for component in ComponentType
            if any(c.record.component_type is component for c in cells))
        unacknowledged = self._count(
            "SELECT COUNT(*) FROM shortage_actions WHERE acknowledged = 0"
            " AND kind IN ('hospital_notification', 'stand_down_notice')")
        return ShortageSummary(
            cells=cells[offset:offset + limit], total_cells=len(cells),
            green_cells=counts[AlertLevel.GREEN], amber_cells=counts[AlertLevel.AMBER],
            red_cells=counts[AlertLevel.RED],
            worst_level=cells[0].level if cells else None,
            available_units=sum(item.available_units for item in by_component),
            daily_use=sum((item.daily_use for item in by_component), Fraction(0)),
            units_to_green=sum(item.units_to_green for item in by_component),
            by_component=by_component, unacknowledged_communications=unacknowledged,
            incomplete_cells=self._incomplete_cells(cells))


def _component_rollup(cells: tuple[CellStanding, ...],
                      component: ComponentType) -> ComponentStanding:
    """Roll one component's current cells into its summary row."""
    own = [cell for cell in cells if cell.record.component_type is component]
    return ComponentStanding(
        component_type=component, cells=len(own),
        worst_level=max((cell.level for cell in own),
                        key=lambda level: level.severity),
        available_units=sum(cell.record.available_units for cell in own),
        daily_use=sum((cell.record.daily_use for cell in own), Fraction(0)),
        units_to_green=sum(cell.units_to_green for cell in own))

