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


def mapping(store: Store, mapping_id: str = "MAP-1", *, warm: bool = False,
            at: datetime = NOW) -> cc.MappingStudy:
    hot = ("9", "9") if warm else ("5", "6")
    series = tuple(cc.ProbeSeries(probe_id, tuple(F(text) for text in readings))
                   for probe_id, readings in (("P1", ("3", "4")), ("P2", ("4", "5")),
                                              ("P3", hot)))
    return ColdChainStore(store).record_mapping(
        mapping_id, "EQ-1", RED, at, series=series, interval_minutes=30, actor=ACTOR)


def test_mapping_round_trip_probes_and_audit(store: Store) -> None:
    seed_equipment(store)
    study = mapping(store)
    cold = ColdChainStore(store)
    assert study.outcome is cc.QualificationOutcome.QUALIFIED
    assert study.mean_celsius == F(9, 2) and study.in_band_fraction == 1
    assert study.degree_hours_above == 0 and study.hot_probe == "P3"
    assert [probe.probe_id for probe in cold.probes_for("MAP-1")] == ["P1", "P2", "P3"]
    assert cold.list_mappings(equipment_id="EQ-1")[0].mapping_id == "MAP-1"
    refused("duplicate_mapping", lambda: mapping(store))
    refused("mapping_out_of_order", lambda: mapping(
        store, "MAP-2", at=datetime(2026, 12, 1, tzinfo=timezone.utc)))
    refused("mapping_not_found", lambda: cold.get_mapping("MAP-404"))
    actions = [str(row[0]) for row in store.query(
        "SELECT action FROM audit_log WHERE action LIKE 'cold_chain.mapping%'")]
    assert actions == ["cold_chain.mapping_qualified"]


def test_summary_qualified_then_due_soon_then_overdue(store: Store) -> None:
    seed_equipment(store)
    qualify_all(store)
    mapping(store)
    cold = ColdChainStore(store)
    summary = cold.summary(date(2026, 12, 24))
    assert summary.qualified_count == 1 and not summary.needs_attention
    standing = summary.standings[0]
    assert standing.qualified and standing.reason_codes == ()
    assert standing.stage_outcomes == (("iq", "qualified"), ("oq", "qualified"),
                                       ("pq", "qualified"))
    assert standing.next_due_on == date(2027, 6, 1) and not standing.due_soon
    soon = cold.summary(date(2027, 5, 15))
    assert soon.standings[0].qualified and soon.standings[0].due_soon
    assert soon.needs_attention and soon.overdue_count == 0
    overdue = cold.summary(date(2027, 6, 2))
    assert not overdue.standings[0].qualified and overdue.overdue_count == 1
    assert overdue.standings[0].reason_codes == ("requalification_overdue",)


def test_summary_never_qualified_and_failed_mapping(store: Store) -> None:
    seed_equipment(store)
    seed_equipment(store, "EQ-2", EquipmentKind.FREEZER)
    seed_equipment(store, "EQ-3", EquipmentKind.CENTRIFUGE)
    qualify_all(store)
    failed = mapping(store, warm=True)
    assert failed.outcome is cc.QualificationOutcome.FAILED
    summary = ColdChainStore(store).summary(date(2026, 12, 24))
    by_id = {item.equipment_id: item for item in summary.standings}
    assert set(by_id) == {"EQ-1", "EQ-2"}  # centrifuge is not storage
    assert by_id["EQ-1"].reason_codes == ("mapping_failed",)
    assert by_id["EQ-2"].reason_codes == ("never_qualified",)
    assert by_id["EQ-2"].component_type is None and summary.needs_attention
