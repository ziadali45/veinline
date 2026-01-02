"""Store: qualification prerequisites, audit, mapping, summary."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from cold_chain_helpers import (
    RED,
    F,
    qualify_all,
    seed_equipment,
)
from cold_chain_helpers import (
    store_mapping as mapping,
)
from cold_chain_helpers import (
    store_qualify as qualify,
)
from conftest import NOW, refused
from veinline import cold_chain as cc
from veinline.cold_chain_store import ColdChainStore
from veinline.equipment import EquipmentKind, EquipmentStatus
from veinline.store import Store


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_equipment(store)
    return store


def test_qualify_chain_records_checks_and_audit(store: Store, seeded: Store) -> None:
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


def test_stage_cannot_leapfrog_missing_or_failed_prerequisite(store: Store, seeded: Store) -> None:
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


def test_qualify_refusals(store: Store, seeded: Store) -> None:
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



def test_mapping_round_trip_probes_and_audit(store: Store, seeded: Store) -> None:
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


def test_summary_qualified_then_due_soon_then_overdue(store: Store, seeded: Store) -> None:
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


def test_summary_never_qualified_and_failed_mapping(store: Store, seeded: Store) -> None:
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


def test_retired_storage_and_rejected_excursion_standing(store: Store,
                                                         seeded: Store) -> None:
    seed_equipment(store, "EQ-9", EquipmentKind.FREEZER)
    store.execute("UPDATE equipment SET status = 'retired' WHERE equipment_id = 'EQ-9'")
    refused("equipment_retired", lambda: qualify(
        store, "Q-R", cc.QualificationStage.IQ, equipment_id="EQ-9"))
    qualify_all(store)
    series = tuple(cc.ProbeSeries(probe_id, tuple(F(text) for text in readings))
                   for probe_id, readings in (("P1", ("3", "4", "5")),
                                              ("P2", ("4", "4", "4")),
                                              ("P3", ("9", "9", "9"))))
    ColdChainStore(store).record_mapping(
        "MAP-HOT", "EQ-1", RED, NOW, series=series, interval_minutes=120, actor="nurse-1")
    standing = ColdChainStore(store).summary(date(2026, 12, 24)).standings[0]
    assert standing.reason_codes == ("mapping_failed", "excursion_impact_not_acceptable")
    assert standing.latest_disposition == "reject"


def test_summary_mapping_missing_after_qualification(store: Store,
                                                     seeded: Store) -> None:
    qualify_all(store)
    standing = ColdChainStore(store).summary(date(2026, 12, 24)).standings[0]
    assert standing.reason_codes == ("mapping_missing",)
    assert standing.latest_mapping_outcome is None
