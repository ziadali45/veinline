"""Store: qualification prerequisites, audit, mapping, summary."""

from __future__ import annotations

from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import ACTOR, NOW, refused
from veinline import cold_chain as cc
from veinline.blood import ComponentType
from veinline.cold_chain_store import ColdChainStore
from veinline.equipment import Equipment, EquipmentKind, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.store import Store

RED = ComponentType.RED_CELLS
F = Fraction


def seed_equipment(store: Store, equipment_id: str = "EQ-1",
                   kind: EquipmentKind = EquipmentKind.FRIDGE,
                   status: EquipmentStatus = EquipmentStatus.IN_SERVICE) -> None:
    calibration = date(2027, 1, 1) if kind.needs_calibration else None
    EquipmentStore(store).add_equipment(Equipment(
        equipment_id, kind, f"SN-{equipment_id}", "Cold room", calibration,
        date(2027, 6, 1), status), actor=ACTOR)


def qualify(store: Store, qualification_id: str, stage: cc.QualificationStage, *,
            equipment_id: str = "EQ-1", at: datetime = NOW,
            fail: bool = False) -> cc.Qualification:
    checks = tuple((item, cc.CheckResult.FAIL if fail and index == 0 else cc.CheckResult.PASS)
                   for index, item in enumerate(cc.PROTOCOLS[stage]))
    return ColdChainStore(store).qualify(
        qualification_id, equipment_id, RED, stage, at, checks=checks, setpoint=F(4),
        alarm_low=F(3), alarm_high=F(11, 2), delay_minutes=5, actor=ACTOR)


def qualify_all(store: Store) -> None:
    qualify(store, "Q-IQ", cc.QualificationStage.IQ)
    qualify(store, "Q-OQ", cc.QualificationStage.OQ)
    qualify(store, "Q-PQ", cc.QualificationStage.PQ)


def test_qualify_chain_records_checks_and_audit(store: Store) -> None:
    seed_equipment(store)
    qualify_all(store)
    cold = ColdChainStore(store)
    pq = cold.get_qualification("Q-PQ")
    assert pq.outcome is cc.QualificationOutcome.QUALIFIED
    assert pq.next_due_on == date(2027, 6, 1) and pq.alarm_valid
    assert pq.setpoint_celsius == 4 and pq.alarm_high_celsius == F(11, 2)
    assert [check.item for check in cold.checks_for("Q-PQ")] == sorted(
        cc.PROTOCOLS[cc.QualificationStage.PQ])
    assert [item.qualification_id for item in cold.list_qualifications(
        equipment_id="EQ-1")] == ["Q-IQ", "Q-OQ", "Q-PQ"]
    actions = [str(row[0]) for row in store.query(
        "SELECT action FROM audit_log WHERE action LIKE 'cold_chain%' ORDER BY rowid")]
    assert actions == ["cold_chain.qualified"] * 3


def test_stage_cannot_leapfrog_missing_or_failed_prerequisite(store: Store) -> None:
    seed_equipment(store)
    refused("qualification_prerequisite_missing",
            lambda: qualify(store, "Q-OQ", cc.QualificationStage.OQ))
    failed = qualify(store, "Q-IQ", cc.QualificationStage.IQ, fail=True)
    assert failed.outcome is cc.QualificationOutcome.FAILED
    assert failed.reason_codes == ("protocol_check_failed",) and failed.next_due_on is None
    refused("qualification_prerequisite_missing",
            lambda: qualify(store, "Q-OQ", cc.QualificationStage.OQ))
    qualify(store, "Q-IQ-2", cc.QualificationStage.IQ)
    assert qualify(store, "Q-OQ", cc.QualificationStage.OQ).outcome is (
        cc.QualificationOutcome.QUALIFIED)


def test_qualify_refusals(store: Store) -> None:
    seed_equipment(store)
    seed_equipment(store, "EQ-2", EquipmentKind.CENTRIFUGE)
    seed_equipment(store, "EQ-3", EquipmentKind.FREEZER, EquipmentStatus.MAINTENANCE)
    cold = ColdChainStore(store)
    refused("equipment_not_storage",
            lambda: qualify(store, "Q-1", cc.QualificationStage.IQ, equipment_id="EQ-2"))
    refused("equipment_not_found",
            lambda: qualify(store, "Q-1", cc.QualificationStage.IQ, equipment_id="EQ-9"))
    qualify(store, "Q-1", cc.QualificationStage.IQ)
    refused("duplicate_qualification",
            lambda: qualify(store, "Q-1", cc.QualificationStage.IQ))
    earlier = datetime(2026, 12, 1, tzinfo=timezone.utc)
    refused("qualification_out_of_order",
            lambda: qualify(store, "Q-2", cc.QualificationStage.IQ, at=earlier))
    refused("naive_datetime", lambda: qualify(
        store, "Q-3", cc.QualificationStage.IQ, at=datetime(2026, 12, 24, 9, 30)))
    refused("qualification_not_found", lambda: cold.get_qualification("Q-404"))
    refused("blank_actor", lambda: cold.qualify(
        "Q-4", "EQ-1", RED, cc.QualificationStage.IQ, NOW, checks=(), setpoint=F(4),
        alarm_low=F(3), alarm_high=F(5), delay_minutes=5, actor=" "))
