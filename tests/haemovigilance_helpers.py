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
from veinline.haemovigilance_store import HaemovigilanceStore, RecallReport
from veinline.reactions import ReactionSeverity
from veinline.store import Store
from veinline.timeutil import format_datetime

ISSUED_AT = NOW - timedelta(hours=3)


def _missing(store: Store, table: str, column: str, value: str) -> bool:
    return store.scalar(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (value,)) == 0


def seed_allocation(store: Store, unit_id: str, *, line_id: str, order_id: str,
                    status: str) -> str:
    """One allocation row for ``unit_id``; returns its identifier."""
    allocation_id = f"AL-{unit_id}"
    store.execute("INSERT INTO allocations (allocation_id, line_id, order_id, unit_id, status,"
        " exact_group, allocated_at, reservation_expires_at, allocated_by)"
        " VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)",
        (allocation_id, line_id, order_id, unit_id, status, format_datetime(ISSUED_AT),
         format_datetime(NOW + timedelta(hours=21)), ACTOR))
    return allocation_id


def seed_stock_sibling(store: Store, unit_id: str = "U-STOCK") -> None:
    """An available plasma sibling of DON-1 still in stock."""
    seed_unit(store, unit_id, "DON-1", component_type="plasma", blood_group="A+",
              status="available")


def seed_issue(store: Store, unit_id: str, *, donation_id: str = "DON-1",
               hospital_id: str = "H-1", order_id: str = "ORD-1",
               status: str = "issued") -> str:
    """One unit of ``donation_id`` issued to ``hospital_id``; returns unit id."""
    if _missing(store, "hospitals", "hospital_id", hospital_id):
        make_hospital(store, hospital_id)
    if _missing(store, "donations", "donation_id", donation_id):
        seed_donation(store, donation_id, blood_group="A+")
    seed_unit(store, unit_id, donation_id, blood_group="A+", status=status)
    if status == "discarded":
        store.execute("UPDATE component_units SET discard_reason = 'other' WHERE unit_id = ?",
                      (unit_id,))
    line_id, issue_id = f"{order_id}-L1", f"ISS-{unit_id}"
    stamp = format_datetime(ISSUED_AT)
    if _missing(store, "hospital_orders", "order_id", order_id):
        store.execute("INSERT INTO hospital_orders (order_id, hospital_id, status, urgency,"
                      " placed_at, required_by, placed_by)"
                      " VALUES (?, ?, 'issued', 'urgent', ?, ?, 'lab-north')",
                      (order_id, hospital_id, stamp, format_datetime(NOW + timedelta(hours=9))))
        store.execute("INSERT INTO order_lines (line_id, order_id, component_type, patient_group,"
                      " patient_ref, quantity, required_by)"
                      " VALUES (?, ?, 'red_cells', 'A+', 'PAT-77', 1, ?)",
                      (line_id, order_id, format_datetime(NOW + timedelta(hours=9))))
    allocation_id = seed_allocation(store, unit_id, line_id=line_id, order_id=order_id,
                                    status="issued")
    store.execute("INSERT INTO issues (issue_id, order_id, hospital_id, issued_at, issued_by)"
                  " VALUES (?, ?, ?, ?, ?)", (issue_id, order_id, hospital_id, stamp, ACTOR))
    store.execute("INSERT INTO issue_units (issue_id, allocation_id, unit_id, line_id)"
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
    return AdverseEvent(**{**fields, **overrides})  # type: ignore[arg-type]


def report(store: Store, event: AdverseEvent | None = None, **overrides: object) -> AdverseEvent:
    filed = event or make_event(**overrides)
    return HaemovigilanceStore(store).report_event(
        filed, actor=ACTOR, now=max(NOW, filed.reported_at))


def reported(store: Store, **overrides: object) -> AdverseEvent:
    """U-1 issued to H-1 with the default event already reported."""
    seed_issue(store, "U-1")
    return report(store, **overrides)


def reported_with_stock_sibling(store: Store, **overrides: object) -> AdverseEvent:
    """Reported event whose donation still has U-STOCK in stock."""
    event = reported(store, **overrides)
    seed_stock_sibling(store)
    return event


def recall(store: Store, event_id: str = "AE-1", **kwargs: object) -> RecallReport:
    return HaemovigilanceStore(store).recall_siblings(
        event_id, actor=ACTOR, at=NOW, **kwargs)  # type: ignore[arg-type]


def investigate(store: Store, event_id: str = "AE-1", notes: str = "") -> AdverseEvent:
    return HaemovigilanceStore(store).investigate_event(event_id, actor=ACTOR, notes=notes)


def conclude(store: Store, findings: str, event_id: str = "AE-1", *,
             at: object = NOW, **kwargs: object) -> AdverseEvent:
    return HaemovigilanceStore(store).conclude_event(
        event_id, findings=findings, actor=ACTOR, at=at, **kwargs)  # type: ignore[arg-type]
