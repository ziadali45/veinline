"""Persistence for cold-chain qualification and mapping studies.

Every mutation is one audited transaction. A failed qualification is
recorded with the same care as a pass -- it is the evidence that the
cabinet was challenged and found wanting -- while recording errors
(unknown protocol items, a stage attempted before its prerequisite
passed, backdated runs) refuse the write entirely.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

from veinline import cold_chain as cc
from veinline.blood import ComponentType
from veinline.equipment import Equipment, EquipmentKind, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.failures import block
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

    def _latest_qualification(self, equipment_id: str, component: ComponentType,
                              stage: cc.QualificationStage) -> cc.Qualification | None:
        rows = self._page("cold_chain_qualifications",
                          {"equipment_id": equipment_id, "component_type": component,
                           "stage": stage},
                          "performed_at DESC, qualification_id DESC", cc.Qualification,
                          limit=1)
        return rows[0] if rows else None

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
