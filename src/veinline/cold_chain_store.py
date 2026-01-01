"""Persistence for cold-chain qualification and mapping studies.

Every mutation is one audited transaction. A failed qualification is
recorded with the same care as a pass -- it is the evidence that the
cabinet was challenged and found wanting -- while recording errors
(unknown protocol items, a stage attempted before its prerequisite
passed, backdated runs) refuse the write entirely.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline import cold_chain as cc
from veinline.blood import ComponentType
from veinline.equipment import Equipment, EquipmentKind, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.failures import block
from veinline.records import Reasoned, RecordT
from veinline.repository import Repository
from veinline.timeutil import require_aware
from veinline.validation import require_identifier

# Kinds that hold stock at temperature. A platelet incubator registers
# as ``other``; centrifuges and analysers process samples and are
# never qualified as storage.
_STORAGE_KINDS = frozenset({EquipmentKind.FRIDGE, EquipmentKind.FREEZER, EquipmentKind.OTHER})


class ColdChainStore(Repository):
    """IQ/OQ/PQ runs, mapping studies, and the qualification summary."""

    def _storage_equipment(self, equipment_id: str) -> Equipment:
        equipment = EquipmentStore(self._store).get_equipment(equipment_id)
        if equipment.kind not in _STORAGE_KINDS:
            block(f"equipment {equipment_id} is a {equipment.kind.value}, not storage",
                  "equipment_not_storage")
        if equipment.status is EquipmentStatus.RETIRED:
            block(f"equipment {equipment_id} is retired", "equipment_retired")
        return equipment

    def qualify(self, qualification_id: str, equipment_id: str, component: ComponentType,
                stage: cc.QualificationStage, performed_at: datetime, *,
                checks: tuple[tuple[str, cc.CheckResult], ...], setpoint: Fraction,
                alarm_low: Fraction, alarm_high: Fraction, delay_minutes: int,
                actor: str, notes: str = "") -> cc.Qualification:
        """Record one protocol run and its verdict, pass or fail.

        OQ requires the latest IQ for this equipment and component to
        have qualified, PQ likewise the latest OQ: a stage cannot
        leapfrog a failed prerequisite, and a later failure of the
        prerequisite revokes the right to proceed until it passes
        again.
        """
        require_aware(performed_at, message="performed_at must carry a timezone")
        checked_id = require_identifier(qualification_id, "qualification_id")
        with self._write(actor, at=performed_at) as recorder:
            equipment = self._storage_equipment(equipment_id)
            self._require_new("cold_chain_qualifications", checked_id,
                              "duplicate_qualification")
            latest = self._latest_qualification(equipment.equipment_id, component, stage)
            if latest is not None and performed_at < latest.performed_at:
                block(f"{stage.value} for {equipment_id} already recorded later",
                      "qualification_out_of_order")
            prerequisite = stage.prerequisite
            if prerequisite is not None:
                prior = self._latest_qualification(equipment.equipment_id, component,
                                                   prerequisite)
                if prior is None or prior.outcome is not cc.QualificationOutcome.QUALIFIED:
                    block(f"{stage.value} needs a qualified {prerequisite.value} first",
                          "qualification_prerequisite_missing")
            verdict = cc.assess_qualification(
                stage, component, performed_at.date(), checks, setpoint=setpoint,
                alarm_low=alarm_low, alarm_high=alarm_high, delay_minutes=delay_minutes)
            record = cc.Qualification(
                qualification_id=checked_id, equipment_id=equipment.equipment_id,
                component_type=component, stage=stage, performed_at=performed_at,
                season=verdict.season, outcome=verdict.outcome,
                reason_codes=verdict.reason_codes, checks_passed=verdict.checks_passed,
                checks_total=verdict.checks_total, setpoint_celsius=setpoint,
                alarm_low_celsius=alarm_low, alarm_high_celsius=alarm_high,
                alarm_delay_minutes=delay_minutes, alarm_valid=verdict.alarm.valid,
                next_due_on=verdict.next_due_on, actor=recorder, notes=notes.strip())
            self._insert("cold_chain_qualifications", record)
            for item, result in checks:
                self._insert("cold_chain_checks",
                             cc.QualificationCheck(checked_id, item, result))
            detail = (f"{stage.value} {component.value} {verdict.outcome.value}"
                      f" {verdict.checks_passed}/{verdict.checks_total} checks")
            if verdict.reason_codes:
                detail += f"; {', '.join(verdict.reason_codes)}"
            if verdict.next_due_on is not None:
                detail += f"; requalify by {verdict.next_due_on.isoformat()}"
            action = ("cold_chain.qualified" if verdict.outcome
                      is cc.QualificationOutcome.QUALIFIED
                      else "cold_chain.qualification_failed")
            self._audit_event(recorder, action, checked_id, detail)
        return self.get_qualification(checked_id)

    def _latest(self, table: str, filters: dict[str, object], order: str,
                record_type: type[RecordT]) -> RecordT | None:
        rows = self._page(table, filters, order, record_type, limit=1)
        return rows[0] if rows else None

    def _latest_qualification(self, equipment_id: str, component: ComponentType,
                              stage: cc.QualificationStage) -> cc.Qualification | None:
        return self._latest("cold_chain_qualifications",
                            {"equipment_id": equipment_id, "component_type": component,
                             "stage": stage},
                            "performed_at DESC, qualification_id DESC", cc.Qualification)

    def get_qualification(self, qualification_id: str) -> cc.Qualification:
        return self._get("cold_chain_qualifications", qualification_id,
                         "qualification_not_found", cc.Qualification)

    def list_qualifications(self, *, equipment_id: str | None = None,
                            stage: cc.QualificationStage | None = None,
                            limit: int = 100, offset: int = 0) -> tuple[cc.Qualification, ...]:
        return self._page("cold_chain_qualifications",
                          {"equipment_id": equipment_id, "stage": stage},
                          "performed_at, qualification_id", cc.Qualification,
                          limit=limit, offset=offset)

    def checks_for(self, qualification_id: str) -> tuple[cc.QualificationCheck, ...]:
        self.get_qualification(qualification_id)
        return self._page("cold_chain_checks", {"qualification_id": qualification_id},
                          "item", cc.QualificationCheck, limit=100)

    def record_mapping(self, mapping_id: str, equipment_id: str, component: ComponentType,
                       started_at: datetime, *, series: tuple[cc.ProbeSeries, ...],
                       interval_minutes: int, actor: str,
                       notes: str = "") -> cc.MappingStudy:
        """Record one mapping study with its per-probe statistics.

        A failed study is recorded like a failed qualification; only
        malformed series (too few probes, ragged counts, implausible
        readings) refuse the write.
        """
        require_aware(started_at, message="started_at must carry a timezone")
        checked_id = require_identifier(mapping_id, "mapping_id")
        with self._write(actor, at=started_at) as recorder:
            equipment = self._storage_equipment(equipment_id)
            self._require_new("cold_chain_mappings", checked_id, "duplicate_mapping")
            latest = self._latest_mapping(equipment.equipment_id, component)
            if latest is not None and started_at < latest.started_at:
                block(f"mapping for {equipment_id} already recorded later",
                      "mapping_out_of_order")
            study = cc.assess_mapping(component, series, interval_minutes=interval_minutes)
            record = cc.MappingStudy(
                mapping_id=checked_id, equipment_id=equipment.equipment_id,
                component_type=component, started_at=started_at,
                interval_minutes=interval_minutes, probe_count=len(study.probes),
                reading_count=study.reading_count, outcome=study.outcome,
                reason_codes=study.reason_codes, mean_celsius=study.mean_celsius,
                variance_celsius2=study.variance_celsius2,
                median_celsius=study.median_celsius,
                minimum_celsius=study.minimum_celsius,
                maximum_celsius=study.maximum_celsius, hot_probe=study.hot_probe,
                cold_probe=study.cold_probe, uniformity_celsius=study.uniformity_celsius,
                in_band_fraction=study.in_band_fraction,
                mean_kinetic_temperature_celsius=study.mean_kinetic_temperature_celsius,
                degree_hours_above=study.excursion.degree_hours_above,
                degree_hours_below=study.excursion.degree_hours_below,
                disposition=study.excursion.disposition, actor=recorder,
                notes=notes.strip())
            self._insert("cold_chain_mappings", record)
            for probe in study.probes:
                self._insert("cold_chain_mapping_probes", cc.MappingProbe(
                    probe.probe_id, probe.reading_count, checked_id,
                    mean_celsius=probe.mean_celsius,
                    variance_celsius2=probe.variance_celsius2,
                    minimum_celsius=probe.minimum_celsius,
                    maximum_celsius=probe.maximum_celsius,
                    degree_hours_above=probe.degree_hours_above,
                    degree_hours_below=probe.degree_hours_below))
            detail = (f"{component.value} mapping {study.outcome.value};"
                      f" hot {study.hot_probe} cold {study.cold_probe};"
                      f" uniformity {study.uniformity_celsius} C;"
                      f" degree-hours {study.excursion.degree_hours_total}"
                      f" {study.excursion.disposition.value}")
            if study.reason_codes:
                detail += f"; {', '.join(study.reason_codes)}"
            action = ("cold_chain.mapping_qualified" if study.outcome
                      is cc.QualificationOutcome.QUALIFIED else "cold_chain.mapping_failed")
            self._audit_event(recorder, action, checked_id, detail)
        return self.get_mapping(checked_id)

    def _latest_mapping(self, equipment_id: str,
                        component: ComponentType) -> cc.MappingStudy | None:
        return self._latest("cold_chain_mappings",
                            {"equipment_id": equipment_id, "component_type": component},
                            "started_at DESC, mapping_id DESC", cc.MappingStudy)

    def get_mapping(self, mapping_id: str) -> cc.MappingStudy:
        return self._get("cold_chain_mappings", mapping_id, "mapping_not_found",
                         cc.MappingStudy)

    def list_mappings(self, *, equipment_id: str | None = None,
                      limit: int = 100, offset: int = 0) -> tuple[cc.MappingStudy, ...]:
        return self._page("cold_chain_mappings", {"equipment_id": equipment_id},
                          "started_at, mapping_id", cc.MappingStudy,
                          limit=limit, offset=offset)

    def probes_for(self, mapping_id: str) -> tuple[cc.MappingProbe, ...]:
        self.get_mapping(mapping_id)
        return self._page("cold_chain_mapping_probes", {"mapping_id": mapping_id},
                          "probe_id", cc.MappingProbe, limit=1000)

    def summary(self, on: date) -> ColdChainSummary:
        """Every storage asset judged per component it claims to hold.

        An asset with no qualification or mapping at all stands as
        never qualified; retired assets and non-storage kinds are not
        chased. Qualified means the latest IQ, OQ, and PQ all passed,
        none is overdue on ``on``, and the latest mapping qualified
        with an acceptable excursion disposition.
        """
        assets = [item for item in EquipmentStore(self._store).list_equipment(limit=1000)
                  if item.kind in _STORAGE_KINDS
                  and item.status is not EquipmentStatus.RETIRED]
        standings = [standing for asset in assets
                     for standing in self._standings_for(asset, on)]
        standings.sort(key=lambda item: (item.equipment_id,
                                         item.component_type.value
                                         if item.component_type else ""))
        return ColdChainSummary(
            on, tuple(standings),
            sum(1 for item in standings if item.qualified),
            sum(1 for item in standings if "requalification_overdue" in item.reason_codes))

    def _standings_for(self, asset: Equipment,
                       on: date) -> list[QualificationStanding]:
        components = {record.component_type for record in
                      self.list_qualifications(equipment_id=asset.equipment_id, limit=1000)}
        components.update(record.component_type for record in
                          self.list_mappings(equipment_id=asset.equipment_id, limit=1000))
        if not components:
            return [QualificationStanding(asset.equipment_id, asset.kind, None,
                                          tuple((stage.value, None)
                                                for stage in cc.QualificationStage),
                                          False, None, False, None, None,
                                          reason_codes=("never_qualified",))]
        return [self._standing(asset, component, on)
                for component in sorted(components, key=lambda item: item.value)]

    def _standing(self, asset: Equipment, component: ComponentType,
                  on: date) -> QualificationStanding:
        reasons: list[str] = []
        outcomes: list[tuple[str, str | None]] = []
        dues: list[date] = []
        for stage in cc.QualificationStage:
            latest = self._latest_qualification(asset.equipment_id, component, stage)
            outcomes.append((stage.value, latest.outcome.value if latest else None))
            if latest is None:
                reasons.append(f"{stage.value}_missing")
            elif latest.outcome is not cc.QualificationOutcome.QUALIFIED:
                reasons.append(f"{stage.value}_failed")
            elif latest.next_due_on is not None:
                dues.append(latest.next_due_on)
                if latest.next_due_on < on:
                    reasons.append("requalification_overdue")
        mapping = self._latest_mapping(asset.equipment_id, component)
        if mapping is None:
            reasons.append("mapping_missing")
        else:
            if mapping.outcome is not cc.QualificationOutcome.QUALIFIED:
                reasons.append("mapping_failed")
            if mapping.disposition is not cc.ExcursionDisposition.ACCEPT:
                reasons.append("excursion_impact_not_acceptable")
        next_due = min(dues) if dues else None
        due_soon = (next_due is not None and on <= next_due
                    <= on + timedelta(days=DUE_SOON_DAYS))
        return QualificationStanding(
            asset.equipment_id, asset.kind, component, tuple(outcomes), not reasons,
            next_due, due_soon, mapping.outcome.value if mapping else None,
            mapping.disposition.value if mapping else None,
            reason_codes=tuple(dict.fromkeys(reasons)))


@dataclass(frozen=True)
class QualificationStanding(Reasoned):
    """One storage asset judged for one component on one date."""

    equipment_id: str
    kind: EquipmentKind
    component_type: ComponentType | None
    stage_outcomes: tuple[tuple[str, str | None], ...]
    qualified: bool
    next_due_on: date | None
    due_soon: bool
    latest_mapping_outcome: str | None
    latest_disposition: str | None


@dataclass(frozen=True)
class ColdChainSummary:
    on: date
    standings: tuple[QualificationStanding, ...]
    qualified_count: int
    overdue_count: int

    @property
    def needs_attention(self) -> bool:
        return any(not standing.qualified or standing.due_soon
                   for standing in self.standings)


# Requalification inside this window is chased before it lapses.
DUE_SOON_DAYS = 30
