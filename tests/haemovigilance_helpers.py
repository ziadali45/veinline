"""Factories for haemovigilance tests: issued units and events.

Units, orders, allocations, and issues are seeded directly (the
documented ``seed_*`` exception in conftest): the subject under test
is vigilance, not the ordering path that produced the issue note.
"""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, seed_donation, seed_unit
from order_helpers import make_hospital
from veinline.haemovigilance import (
    AdverseEvent,
    AdverseReactionType,
    EventOutcome,
    Imputability,
    OnsetTiming,
)
from veinline.haemovigilance_store import HaemovigilanceStore
from veinline.reactions import ReactionSeverity
from veinline.store import Store
from veinline.timeutil import format_datetime

ISSUED_AT = NOW - timedelta(hours=3)


def seed_issue(store: Store, unit_id: str, *, donation_id: str = "DON-1",
               hospital_id: str = "H-1", order_id: str = "ORD-1",
               status: str = "issued") -> str:
    """One unit of ``donation_id`` issued to ``hospital_id``; returns unit id."""
    if not store.exists("SELECT 1 FROM hospitals WHERE hospital_id = ?", (hospital_id,)):
        make_hospital(store, hospital_id)
    if not store.exists("SELECT 1 FROM donations WHERE donation_id = ?", (donation_id,)):
        seed_donation(store, donation_id, blood_group="A+")
    seed_unit(store, unit_id, donation_id, blood_group="A+", status=status)
    if status == "discarded":
        store.execute("UPDATE component_units SET discard_reason = 'other' WHERE unit_id = ?",
                      (unit_id,))
    line_id, allocation_id, issue_id = f"{order_id}-L1", f"AL-{unit_id}", f"ISS-{unit_id}"
    stamp = format_datetime(ISSUED_AT)
    if not store.exists("SELECT 1 FROM hospital_orders WHERE order_id = ?", (order_id,)):
        store.execute(
            "INSERT INTO hospital_orders (order_id, hospital_id, status, urgency, placed_at,"
            " required_by, placed_by) VALUES (?, ?, 'issued', 'urgent', ?, ?, 'lab-north')",
            (order_id, hospital_id, stamp, format_datetime(NOW + timedelta(hours=9))))
        store.execute(
            "INSERT INTO order_lines (line_id, order_id, component_type, patient_group,"
            " patient_ref, quantity, required_by) VALUES (?, ?, 'red_cells', 'A+', 'PAT-77',"
            " 1, ?)", (line_id, order_id, format_datetime(NOW + timedelta(hours=9))))
    store.execute(
        "INSERT INTO allocations (allocation_id, line_id, order_id, unit_id, status,"
        " exact_group, allocated_at, reservation_expires_at, allocated_by)"
        " VALUES (?, ?, ?, ?, 'issued', 1, ?, ?, ?)",
        (allocation_id, line_id, order_id, unit_id, stamp,
         format_datetime(NOW + timedelta(hours=21)), ACTOR))
    store.execute(
        "INSERT INTO issues (issue_id, order_id, hospital_id, issued_at, issued_by)"
        " VALUES (?, ?, ?, ?, ?)", (issue_id, order_id, hospital_id, stamp, ACTOR))
    store.execute(
        "INSERT INTO issue_units (issue_id, allocation_id, unit_id, line_id)"
        " VALUES (?, ?, ?, ?)", (issue_id, allocation_id, unit_id, line_id))
    return unit_id


def make_event(event_id: str = "AE-1", **overrides: object) -> AdverseEvent:
    fields: dict[str, object] = {
        "event_id": event_id, "unit_id": "U-1", "hospital_id": "H-1", "reported_at": NOW,
        "onset_timing": OnsetTiming.IMMEDIATE,
        "reaction_type": AdverseReactionType.HAEMOLYTIC,
        "severity": ReactionSeverity.SEVERE, "imputability": Imputability.PROBABLE,
        "outcome": EventOutcome.RECOVERING, "description": "rigors and dark urine",
    }
    fields.update(overrides)
    return AdverseEvent(**fields)  # type: ignore[arg-type]


def report(store: Store, event: AdverseEvent | None = None, **overrides: object) -> AdverseEvent:
    filed = event or make_event(**overrides)
    return HaemovigilanceStore(store).report_event(
        filed, actor=ACTOR, now=max(NOW, filed.reported_at))
