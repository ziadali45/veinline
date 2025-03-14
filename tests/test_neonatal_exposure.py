"""Aliquot issue/transfusion linkage and donor-exposure reporting."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from neonatal_helpers import RC, STRICT, add_parent
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.neonatal import AliquotStatus
from veinline.neonatal_store import NeonatalStore
from veinline.store import Store
from veinline.timeutil import format_datetime

pytest_plugins = ["neonatal_helpers"]

LATER = NOW + timedelta(hours=2)


def reserve_set(baby_store: Store, unit_id: str, donor_id: str) -> NeonatalStore:
    add_parent(baby_store, unit_id, donor_id=donor_id)
    outcome = NeonatalStore(baby_store).reserve("BABY-1", RC, STRICT, actor=ACTOR, at=NOW,
                                           aliquot_count=4)
    assert outcome.aliquot_set is not None
    return NeonatalStore(baby_store)


def test_issue_transfuse_and_exposure_counts_one_donor(baby_store: Store) -> None:
    neonatal = reserve_set(baby_store, "U-1", "D-7")
    before = neonatal.exposure("BABY-1")
    assert before.distinct_donors == 0 and before.reserved_donor_ids == ("D-7",)
    assert before.reserved_aliquots == 4 and before.aliquot_sets == 1
    for sequence in (1, 2):
        aliquot_id = f"NEO-BABY-1-1-A{sequence}"
        issued = neonatal.record_issue(aliquot_id, actor=ACTOR, at=LATER)
        assert issued.status is AliquotStatus.ISSUED and issued.issued_by == ACTOR
        done = neonatal.record_transfusion(aliquot_id, actor=ACTOR,
                                           at=LATER + timedelta(hours=1))
        assert done.transfused_volume_ml == 38
    assert fetch_unit(baby_store, "U-1-N1").status is ComponentStatus.ISSUED
    report = neonatal.exposure("BABY-1")
    assert report.distinct_donors == 1 and report.exposed_donor_ids == ("D-7",)
    counts = (report.reserved_aliquots, report.transfused_aliquots, report.transfused_ml)
    assert counts == (2, 2, 76)
    # A second dedicated set from another donor adds exactly one exposure.
    reserve_set(baby_store, "U-2", "D-8")
    neonatal.record_issue("NEO-BABY-1-2-A1", actor=ACTOR, at=LATER)
    updated = neonatal.exposure("BABY-1")
    assert updated.exposed_donor_ids == ("D-7", "D-8") and updated.distinct_donors == 2
    assert updated.aliquot_sets == 2 and updated.issued_aliquots == 1
    refused("patient_not_found", lambda: neonatal.exposure("BABY-9"))


def test_issue_and_transfusion_refusals(baby_store: Store) -> None:
    neonatal = reserve_set(baby_store, "U-1", "D-9")
    refused("aliquot_not_issued", lambda: neonatal.record_transfusion(
        "NEO-BABY-1-1-A1", actor=ACTOR, at=LATER))
    neonatal.record_issue("NEO-BABY-1-1-A1", actor=ACTOR, at=LATER)
    refused("aliquot_not_reserved", lambda: neonatal.record_issue(
        "NEO-BABY-1-1-A1", actor=ACTOR, at=LATER))
    refused("volume_exceeds_aliquot", lambda: neonatal.record_transfusion(
        "NEO-BABY-1-1-A1", actor=ACTOR, at=LATER, volume_ml=39))
    refused("transfusion_before_issue", lambda: neonatal.record_transfusion(
        "NEO-BABY-1-1-A1", actor=ACTOR, at=NOW))
    refused("aliquot_expired", lambda: neonatal.record_issue(
        "NEO-BABY-1-1-A2", actor=ACTOR, at=NOW + timedelta(days=31)))
    partial = neonatal.record_transfusion("NEO-BABY-1-1-A1", actor=ACTOR, at=LATER,
                                          volume_ml=30)
    assert partial.transfused_volume_ml == 30


def seed_issue_chain(baby_store: Store, unit_id: str) -> None:
    stamp = format_datetime(NOW)
    baby_store.execute("INSERT INTO hospitals (hospital_id, name) VALUES ('H-1', 'General')")
    baby_store.execute("INSERT INTO hospital_orders (order_id, hospital_id, urgency, placed_at,"
                  " required_by, placed_by) VALUES ('ORD-1', 'H-1', 'urgent', ?, ?, 'n-1')",
                  (stamp, format_datetime(NOW + timedelta(days=1))))
    baby_store.execute("INSERT INTO order_lines (line_id, order_id, component_type, patient_group,"
                  " patient_ref, quantity, required_by)"
                  " VALUES ('ORD-1-L1', 'ORD-1', 'red_cells', 'O-', 'BABY-1', 1, ?)",
                  (format_datetime(NOW + timedelta(days=1)),))
    baby_store.execute("INSERT INTO allocations (allocation_id, line_id, order_id, unit_id,"
                  " exact_group, allocated_at, reservation_expires_at, allocated_by)"
                  " VALUES ('ALLOC-1', 'ORD-1-L1', 'ORD-1', ?, 1, ?, ?, 'n-1')",
                  (unit_id, stamp, format_datetime(NOW + timedelta(hours=24))))
    baby_store.execute("INSERT INTO issues (issue_id, order_id, hospital_id, issued_at, issued_by)"
                  " VALUES ('ISS-1', 'ORD-1', 'H-1', ?, 'n-1')", (stamp,))
    baby_store.execute("INSERT INTO issue_units (issue_id, allocation_id, unit_id, line_id)"
                  " VALUES ('ISS-1', 'ALLOC-1', ?, 'ORD-1-L1')", (unit_id,))
    baby_store.execute("UPDATE component_units SET status = 'issued' WHERE unit_id = ?", (unit_id,))


def test_linkage_to_existing_issue_and_transfusion(baby_store: Store) -> None:
    neonatal = reserve_set(baby_store, "U-1", "D-10")
    seed_issue_chain(baby_store, "U-1-N1")
    refused("issue_unit_mismatch", lambda: neonatal.record_issue(
        "NEO-BABY-1-1-A2", actor=ACTOR, at=LATER, issue_id="ISS-1"))
    issued = neonatal.record_issue("NEO-BABY-1-1-A1", actor=ACTOR, at=LATER, issue_id="ISS-1")
    assert issued.issue_id == "ISS-1" and issued.issued_at == NOW
    baby_store.execute("INSERT INTO recipients (recipient_ref, blood_group, registered_at,"
                  " registered_by) VALUES ('BABY-1', 'O-', ?, 'n-1')", (format_datetime(NOW),))
    baby_store.execute("INSERT INTO transfusions (transfusion_id, unit_id, recipient_ref,"
                  " hospital_id, order_id, issue_id, allocation_id, transfused_at, outcome,"
                  " volume_ml, recorded_by) VALUES ('TXN-1', 'U-1-N1', 'BABY-1', 'H-1',"
                  " 'ORD-1', 'ISS-1', 'ALLOC-1', ?, 'completed', 38, 'n-1')",
                  (format_datetime(LATER),))
    refused("transfusion_not_found", lambda: neonatal.record_transfusion(
        "NEO-BABY-1-1-A1", actor=ACTOR, at=LATER, transfusion_id="TXN-9"))
    refused("transfusion_link_mismatch", lambda: neonatal.record_transfusion(
        "NEO-BABY-1-1-A1", actor=ACTOR, at=LATER, volume_ml=30, transfusion_id="TXN-1"))
    done = neonatal.record_transfusion("NEO-BABY-1-1-A1", actor=ACTOR,
                                       at=LATER + timedelta(hours=3), transfusion_id="TXN-1")
    assert done.transfusion_id == "TXN-1" and done.transfused_at == LATER
