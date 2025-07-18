"""Persistence for wastage events, summaries, Pareto, expiry risk.

Recording an event is the managed path for losing a unit: a live
unit is moved to discarded (or expired, for an expiry loss at or
after its expiry) in the same transaction as the event and audit
rows, so stock and wastage history can never disagree. A unit
already discarded or expired through the older paths may still
gain its event afterwards -- that backfill is how historical
losses enter root-cause analysis -- but a unit that was issued,
pooled, or split was not wasted here and is refused.

Summary rates resolve wasted events against issued units in the
same period. Site attribution for an issued unit is its last
recorded placement before issue (issue clears the shelf location);
units never placed, and wastage with no site, fall under
``(unplaced)`` rather than vanishing from the site breakdown.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.component_records import ComponentRepository
from veinline.components import ComponentStatus, ComponentUnit, DiscardReason
from veinline.failures import block
from veinline.forecasting import ForecastMethod, daily_forecast
from veinline.records import from_row
from veinline.reporting_store import ReportingStore, require_period
from veinline.repository import chosen
from veinline.timeutil import format_datetime
from veinline.wastage import (
    DEFAULT_UNIT_COST_MINOR,
    ExpiringUnit,
    ExpiryRiskCell,
    ParetoRow,
    RateCell,
    TargetAssessment,
    WastageEvent,
    WastageReason,
    assess_target,
    avoidable_share,
    expiry_risk,
    pareto,
    target_for,
    validate_wastage_event,
    vital_few,
)

UNPLACED_SITE = "(unplaced)"

# Wastage reason to the unit discard reason the older lifecycle
# records, so a managed loss reads the same in unit history.
_DISCARD_REASONS: dict[WastageReason, DiscardReason] = {
    WastageReason.EXPIRED: DiscardReason.EXPIRED,
    WastageReason.OUTDATED_STOCK: DiscardReason.QUALITY_FAILURE,
    WastageReason.TEMPERATURE_EXCURSION: DiscardReason.TEMPERATURE_EXCURSION,
    WastageReason.TRANSPORT_FAILURE: DiscardReason.TEMPERATURE_EXCURSION,
    WastageReason.BROKEN: DiscardReason.BAG_DAMAGE,
    WastageReason.CLINICAL_DISCARD: DiscardReason.OTHER,
    WastageReason.REACTIVE_TEST: DiscardReason.REACTIVE_TEST,
    WastageReason.QUALITY_FAILURE: DiscardReason.QUALITY_FAILURE,
    WastageReason.LABELLING_ERROR: DiscardReason.OTHER,
    WastageReason.OTHER: DiscardReason.OTHER,
}

_LIVE_STATUSES = frozenset({ComponentStatus.QUARANTINED, ComponentStatus.AVAILABLE,
                            ComponentStatus.RESERVED, ComponentStatus.RETURN_QUARANTINE})


@dataclass(frozen=True)
class ComponentWastage:
    """One component's rate cell judged against its target."""

    cell: RateCell
    assessment: TargetAssessment


@dataclass(frozen=True)
class WastageSummary:
    """Period wastage overall and by component, group, site, month."""

    date_from: date
    date_to: date
    overall: RateCell
    by_component: tuple[ComponentWastage, ...]
    by_group: tuple[RateCell, ...]
    by_site: tuple[RateCell, ...]
    by_period: tuple[RateCell, ...]  # calendar months, YYYY-MM
    avoidable_share: Fraction | None
    total_cost_minor: int

    @property
    def breaches(self) -> tuple[ComponentWastage, ...]:
        return tuple(row for row in self.by_component if row.assessment.breached)

    @property
    def warnings(self) -> tuple[ComponentWastage, ...]:
        return tuple(row for row in self.by_component
                     if row.assessment.band.value == "warning")


@dataclass(frozen=True)
class WastagePareto:
    """Root-cause ranking for a period, vital few marked by prefix."""

    date_from: date
    date_to: date
    rows: tuple[ParetoRow, ...]
    vital: tuple[ParetoRow, ...]
    total_units: int
    total_cost_minor: int
    avoidable_share: Fraction | None



class WastageStore(ComponentRepository):
    """Wastage events and their analytics against one database."""

    def record(self, event_id: str, unit_id: str, reason: WastageReason, *,
               wasted_at: datetime, location_id: str | None = None,
               unit_cost_minor: int | None = None, notes: str = "",
               actor: str) -> WastageEvent:
        """Record one unit's loss, moving a live unit out of stock.

        Site defaults to the unit's shelf location and cost to the
        component default; both may be stated explicitly. An expiry
        loss before the unit's expiry, and any loss dated before
        the unit existed, are refused as inconsistent history.
        """
        with self._write(actor, wasted_at) as recorder:
            unit = self._fetch(unit_id)
            self._require_new("wastage_events", event_id, "duplicate_wastage_event")
            if self.event_for_unit(unit_id) is not None:
                block(f"unit {unit_id} already has a wastage event",
                      "duplicate_wastage_event")
            self._check_unit_loss(unit, reason, wasted_at)
            site = location_id if location_id is not None else unit.location_id
            if site is not None and not self._exists(
                    "SELECT 1 FROM storage_locations WHERE location_id = ?", (site,)):
                block(f"storage location {site} not found", "location_not_found")
            event = validate_wastage_event(WastageEvent(
                event_id, unit_id, unit.component_type, unit.blood_group, site,
                reason, wasted_at, recorder, unit.volume_ml,
                DEFAULT_UNIT_COST_MINOR[unit.component_type]
                if unit_cost_minor is None else unit_cost_minor, notes))
            self._insert("wastage_events", event)
            self._move_unit_out(unit, event)
            detail = (f"{unit_id} {reason.value} at {site or UNPLACED_SITE}"
                      f" cost {event.unit_cost_minor} minor")
            self._audit_event(recorder, "wastage.record", event.event_id, detail)
            self._audit_unit(recorder, "wastage.recorded", unit_id, detail)
        return event

    def _check_unit_loss(self, unit: ComponentUnit, reason: WastageReason,
                         wasted_at: datetime) -> None:
        if wasted_at < unit.created_at:
            block(f"{unit.unit_id} did not exist at {wasted_at.isoformat()}",
                  "wastage_before_creation")
        if unit.status not in _LIVE_STATUSES | {ComponentStatus.DISCARDED,
                                                ComponentStatus.EXPIRED}:
            block(f"unit {unit.unit_id} is {unit.status.value}, not wasted here",
                  "unit_not_wastable")
        if reason is WastageReason.EXPIRED and wasted_at < unit.expires_at:
            block(f"{unit.unit_id} expires {unit.expires_at.isoformat()},"
                  " so it cannot be expiry wastage yet", "unit_not_expired_yet")
        if unit.status is ComponentStatus.EXPIRED and reason is not WastageReason.EXPIRED:
            block(f"unit {unit.unit_id} expired; its reason is expired",
                  "wastage_reason_mismatch")

    def _move_unit_out(self, unit: ComponentUnit, event: WastageEvent) -> None:
        """Take a live unit out of stock; terminal units stay as found."""
        if unit.status not in _LIVE_STATUSES:
            return
        if event.reason is WastageReason.EXPIRED:
            moved = unit.transition_to(ComponentStatus.EXPIRED)
            changes: dict[str, object] = {"status": moved.status.value,
                                          "location_id": None}
        else:
            discard = _DISCARD_REASONS[event.reason]
            moved = unit.transition_to(ComponentStatus.DISCARDED, discard_reason=discard)
            changes = {"status": moved.status.value, "discard_reason": discard.value,
                       "location_id": None,
                       "notes": event.notes or unit.notes}
        self._update("component_units", unit.unit_id, changes)

    def event_for_unit(self, unit_id: str) -> WastageEvent | None:
        row = self._query_one("SELECT * FROM wastage_events WHERE unit_id = ?", (unit_id,))
        return from_row(WastageEvent, row) if row is not None else None

    def list_events(self, *, reason: WastageReason | None = None,
                    component_type: ComponentType | None = None,
                    limit: int = 100, offset: int = 0) -> tuple[WastageEvent, ...]:
        filters: dict[str, object] = {"reason": reason, "component_type": component_type}
        return self._page("wastage_events", filters, "wasted_at, event_id",
                          WastageEvent, limit=limit, offset=offset)

    def summary(self, date_from: date, date_to: date, *,
                component_type: ComponentType | None = None,
                blood_group: BloodGroup | None = None) -> WastageSummary:
        """Exact rates by component, group, site, and month for a period.

        Every component appears in ``by_component`` (judged against
        its target, ``no_data`` when nothing resolved) unless a
        component filter narrows the scope; other dimensions list
        the slices that actually resolved units.
        """
        start, end = require_period(date_from, date_to)
        wasted = self._wasted_rows(start, end, component_type, blood_group)
        issued = self._issued_rows(start, end, component_type, blood_group)
        components = [component_type] if component_type else list(ComponentType)
        by_component = tuple(
            ComponentWastage(cell, assess_target(cell.rate, target_for(component)))
            for component in components
            for cell in [_cell_for("component", component.value, wasted, issued,
                                   "component_type")])
        reason_counts = _reason_counts(wasted)
        overall = _cell_for("overall", "all", wasted, issued, None)
        return WastageSummary(
            date_from, date_to, overall, by_component,
            _dimension_cells("group", wasted, issued, "blood_group"),
            _dimension_cells("site", wasted, issued, "site"),
            _dimension_cells("period", wasted, issued, "period"),
            avoidable_share(reason_counts), overall.cost_minor)

    def pareto(self, date_from: date, date_to: date, *,
               component_type: ComponentType | None = None,
               blood_group: BloodGroup | None = None) -> WastagePareto:
        """Root-cause Pareto for a period, vital few included."""
        start, end = require_period(date_from, date_to)
        counts = _reason_counts(self._wasted_rows(start, end, component_type, blood_group))
        rows = pareto(counts)
        return WastagePareto(
            date_from, date_to, rows, vital_few(rows),
            sum(row.units for row in rows), sum(row.cost_minor for row in rows),
            avoidable_share(counts))

    def expiry_risk(self, *, at: datetime, horizon_days: int = 7,
                    history_days: int = 28,
                    component_type: ComponentType | None = None,
                    blood_group: BloodGroup | None = None
                    ) -> tuple[ExpiryRiskCell, ...]:
        """Expiring shelf stock against forecast daily demand per cell.

        Demand is the moving average of issued units over complete
        past days (the reporting forecast), so a cell with no issue
        history forecasts zero and everything expiring is at risk.
        Reserved and quarantined units count: they occupy the shelf
        and expire on the same clock as available ones.
        """
        deadline = format_datetime(at + timedelta(days=horizon_days))
        conditions = chosen([
            ("component_type = ?", component_type.value if component_type else None),
            ("blood_group = ?", blood_group.value if blood_group else None)])
        where = "".join(f" AND {condition}" for condition, _ in conditions)
        rows = self._query(
            "SELECT unit_id, component_type, blood_group, expires_at, location_id"
            " FROM component_units WHERE status IN"
            " ('quarantined', 'available', 'reserved', 'return_quarantine')"
            f" AND expires_at <= ?{where} ORDER BY expires_at, unit_id",
            (deadline, *(value for _, value in conditions)))
        units = [from_row(ExpiringUnit, row) for row in rows]
        reports = ReportingStore(self._store)
        demand: dict[tuple[ComponentType, BloodGroup], Fraction] = {}
        for cell_key in {(unit.component_type, unit.blood_group) for unit in units}:
            series = reports.demand_series(cell_key[0], cell_key[1], now=at,
                                           history_days=history_days)
            demand[cell_key] = daily_forecast(series.points, ForecastMethod.MOVING_AVERAGE,
                                              window=min(7, history_days))
        return expiry_risk(units, daily_demand=demand, at=at,
                           horizon_days=horizon_days)

    def _wasted_rows(self, start: str, end: str,
                     component_type: ComponentType | None,
                     blood_group: BloodGroup | None) -> list[sqlite3.Row]:
        conditions = chosen([
            ("component_type = ?", component_type.value if component_type else None),
            ("blood_group = ?", blood_group.value if blood_group else None)])
        where = "".join(f" AND {condition}" for condition, _ in conditions)
        return self._query(
            "SELECT component_type, blood_group,"
            f" COALESCE(location_id, '{UNPLACED_SITE}') AS site,"
            " substr(wasted_at, 1, 7) AS period, reason, COUNT(*) AS units,"
            " SUM(unit_cost_minor) AS cost_minor FROM wastage_events"
            f" WHERE substr(wasted_at, 1, 10) BETWEEN ? AND ?{where}"
            " GROUP BY component_type, blood_group, site, period, reason",
            (start, end, *(value for _, value in conditions)))

    def _issued_rows(self, start: str, end: str,
                     component_type: ComponentType | None,
                     blood_group: BloodGroup | None) -> list[sqlite3.Row]:
        conditions = chosen([
            ("u.component_type = ?", component_type.value if component_type else None),
            ("u.blood_group = ?", blood_group.value if blood_group else None)])
        where = "".join(f" AND {condition}" for condition, _ in conditions)
        # Site is the last placement before issue; issue itself
        # clears the unit's shelf location.
        last_site = ("(SELECT m.to_location_id FROM component_movements m"
                     " WHERE m.unit_id = u.unit_id AND m.moved_at <= i.issued_at"
                     " ORDER BY m.moved_at DESC, m.movement_id DESC LIMIT 1)")
        return self._query(
            "SELECT u.component_type, u.blood_group,"
            f" COALESCE({last_site}, '{UNPLACED_SITE}') AS site,"
            " substr(i.issued_at, 1, 7) AS period, COUNT(*) AS units"
            " FROM issues i JOIN issue_units iu ON iu.issue_id = i.issue_id"
            " JOIN component_units u ON u.unit_id = iu.unit_id"
            f" WHERE substr(i.issued_at, 1, 10) BETWEEN ? AND ?{where}"
            " GROUP BY u.component_type, u.blood_group, site, period",
            (start, end, *(value for _, value in conditions)))


def _reason_counts(wasted: list[sqlite3.Row]) -> dict[WastageReason, tuple[int, int]]:
    counts: dict[WastageReason, tuple[int, int]] = {}
    for row in wasted:
        reason = WastageReason.parse(str(row["reason"]))
        units, cost = counts.get(reason, (0, 0))
        counts[reason] = (units + int(row["units"]), cost + int(row["cost_minor"]))
    return counts


def _cell_for(dimension: str, key: str, wasted: list[sqlite3.Row],
              issued: list[sqlite3.Row], column: str | None) -> RateCell:
    """One rate cell; ``column=None`` is the overall cell."""
    def match(row: sqlite3.Row) -> bool:
        return column is None or str(row[column]) == key

    return RateCell(
        dimension, key,
        sum(int(r["units"]) for r in wasted if match(r)),
        sum(int(r["units"]) for r in issued if match(r)),
        sum(int(r["cost_minor"]) for r in wasted if match(r)))


def _dimension_cells(dimension: str, wasted: list[sqlite3.Row],
                     issued: list[sqlite3.Row], column: str) -> tuple[RateCell, ...]:
    keys = sorted({str(r[column]) for r in wasted} | {str(r[column]) for r in issued})
    return tuple(_cell_for(dimension, key, wasted, issued, column) for key in keys)
