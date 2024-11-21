"""Sibling recall: quarantine stock, cancel reservations, notify issued."""

from __future__ import annotations

from conftest import ACTOR, NOW, refused, seed_donation, seed_unit
from haemovigilance_helpers import make_event, report, seed_issue
from order_helpers import make_hospital
from veinline.haemovigilance import AdverseReactionType, Imputability
from veinline.haemovigilance_store import HaemovigilanceStore
from veinline.store import Store
from veinline.timeutil import format_datetime


def unit_status(store: Store, unit_id: str) -> str:
    row = store.query_one("SELECT status FROM component_units WHERE unit_id = ?", (unit_id,))
    return str(row["status"]) if row else "missing"


def seed_reserved_sibling(store: Store, unit_id: str = "U-RES") -> None:
    """A sibling reserved for ORD-9 at H-9, with a live allocation."""
    make_hospital(store, "H-9")
    store.execute(
        "INSERT INTO hospital_orders (order_id, hospital_id, status, urgency, placed_at,"
        " required_by, placed_by) VALUES ('ORD-9', 'H-9', 'placed', 'urgent', ?, ?, 'lab-9')",
        (format_datetime(NOW), format_datetime(NOW)))
    store.execute(
        "INSERT INTO order_lines (line_id, order_id, component_type, patient_group,"
        " patient_ref, quantity, required_by)"
        " VALUES ('ORD-9-L1', 'ORD-9', 'red_cells', 'A+', 'PAT-9', 1, ?)",
        (format_datetime(NOW),))
    seed_unit(store, unit_id, "DON-1", blood_group="A+", status="reserved")
    store.execute(
        "INSERT INTO allocations (allocation_id, line_id, order_id, unit_id, status,"
        " exact_group, allocated_at, reservation_expires_at, allocated_by)"
        " VALUES (?, 'ORD-9-L1', 'ORD-9', ?, 'reserved', 1, ?, ?, ?)",
        (f"AL-{unit_id}", unit_id, format_datetime(NOW), format_datetime(NOW), ACTOR))


def test_recall_quarantines_stock_and_reserved_siblings(store: Store) -> None:
    seed_issue(store, "U-1")
    seed_unit(store, "U-STOCK", "DON-1", component_type="plasma", blood_group="A+",
              status="available")
    seed_reserved_sibling(store)
    seed_unit(store, "U-HELD", "DON-1", blood_group="A+", status="quarantined")
    seed_unit(store, "U-GONE", "DON-1", blood_group="A+", status="discarded")
    store.execute("UPDATE component_units SET discard_reason = 'other' WHERE unit_id = 'U-GONE'")
    seed_issue(store, "U-ELSEWHERE", hospital_id="H-2", order_id="ORD-2")
    seed_donation(store, "DON-OTHER", blood_group="A+")
    seed_unit(store, "U-UNRELATED", "DON-OTHER", blood_group="A+", status="available")
    report(store)

    outcome = HaemovigilanceStore(store).recall_siblings("AE-1", actor=ACTOR, at=NOW)

    assert outcome.decision.required and outcome.decision.reason == "probable_haemolytic"
    assert outcome.recall is not None and outcome.recall.recall_id == "REC-AE-1"
    assert [unit.unit_id for unit in outcome.quarantined] == ["U-RES", "U-STOCK"]
    assert unit_status(store, "U-STOCK") == "quarantined"
    assert unit_status(store, "U-RES") == "quarantined"
    assert unit_status(store, "U-UNRELATED") == "available"
    assert outcome.already_quarantined == ("U-HELD",)
    assert [(s.unit_id, s.order_id, s.hospital_id) for s in outcome.issued_siblings] == [
        ("U-ELSEWHERE", "ORD-2", "H-2")]
    assert outcome.affected_order_ids == ("ORD-2", "ORD-9")
    assert outcome.affected_hospital_ids == ("H-2", "H-9")
    reserved = next(unit for unit in outcome.quarantined if unit.unit_id == "U-RES")
    assert (reserved.previous_status, reserved.allocation_id) == ("reserved", "AL-U-RES")
    allocation = store.query_one(
        "SELECT status, release_reason FROM allocations WHERE allocation_id = 'AL-U-RES'")
    assert allocation is not None
    assert (allocation["status"], allocation["release_reason"]) == (
        "released", "recall REC-AE-1 event AE-1")
    trail = [row["action"] for row in store.audit_trail("vigilance", "AE-1")]
    assert trail == ["vigilance.report", "vigilance.recall"]
    unit_trail = store.audit_trail("component_unit", "U-STOCK")
    assert [row["action"] for row in unit_trail] == ["unit.quarantine"]


def test_recall_reads_back_and_refuses_second_recall(store: Store) -> None:
    seed_issue(store, "U-1")
    seed_unit(store, "U-STOCK", "DON-1", blood_group="A+", status="available")
    report(store)
    vigilance = HaemovigilanceStore(store)
    assert vigilance.find_recall("AE-1") is None
    vigilance.recall_siblings("AE-1", actor=ACTOR, recall_id="REC-77", at=NOW)
    stored = vigilance.find_recall("AE-1")
    assert stored is not None
    recall, units = stored
    assert (recall.recall_id, recall.reason) == ("REC-77", "probable_haemolytic")
    assert [unit.unit_id for unit in units] == ["U-STOCK"]
    refused("recall_already_initiated",
            lambda: vigilance.recall_siblings("AE-1", actor=ACTOR, at=NOW))
    refused("adverse_event_not_found",
            lambda: vigilance.recall_siblings("AE-404", actor=ACTOR, at=NOW))
    refused("blank_actor", lambda: vigilance.recall_siblings("AE-1", actor=" ", at=NOW))


def test_recall_not_required_moves_nothing_but_audits(store: Store) -> None:
    seed_issue(store, "U-1")
    seed_unit(store, "U-STOCK", "DON-1", blood_group="A+", status="available")
    report(store, make_event(reaction_type=AdverseReactionType.FEBRILE,
                             imputability=Imputability.DEFINITE))
    outcome = HaemovigilanceStore(store).recall_siblings("AE-1", actor=ACTOR, at=NOW)
    assert not outcome.decision.required
    assert outcome.decision.reason == "recipient_side_febrile"
    assert outcome.recall is None and outcome.quarantined == ()
    assert unit_status(store, "U-STOCK") == "available"
    trail = store.audit_trail("vigilance", "AE-1")
    assert trail[-1]["action"] == "vigilance.recall_not_required"


def test_recall_follows_pool_lineage(store: Store) -> None:
    seed_issue(store, "U-1")
    seed_unit(store, "U-PARENT", "DON-1", component_type="platelets", blood_group="A+",
              status="pooled")
    seed_donation(store, "DON-2", blood_group="A+")
    seed_unit(store, "U-PARENT-2", "DON-2", component_type="platelets", blood_group="A+",
              status="pooled")
    seed_unit(store, "U-POOL", None, component_type="platelets", blood_group="A+",
              status="available")
    for parent in ("U-PARENT", "U-PARENT-2"):
        store.execute(
            "INSERT INTO component_parents (child_unit_id, parent_unit_id, relation)"
            " VALUES ('U-POOL', ?, 'pool')", (parent,))
    report(store)
    outcome = HaemovigilanceStore(store).recall_siblings("AE-1", actor=ACTOR, at=NOW)
    assert [unit.unit_id for unit in outcome.quarantined] == ["U-POOL"]
    assert unit_status(store, "U-POOL") == "quarantined"
