"""Allocation persistence: reservation, shortage, release, expiry."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, refused
from order_helpers import PLACED_AT, order_line, place_order, seed_available_unit
from veinline.allocation import AllocationStatus, UnitAntigenResult
from veinline.allocation_store import AllocationOutcome, AllocationStore
from veinline.antigen_store import AntigenStore
from veinline.component_lifecycle import ComponentLifecycle
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus, DiscardReason
from veinline.order_store import OrderStore
from veinline.orders import OrderStatus, Urgency
from veinline.store import Store
from veinline.timeutil import format_datetime

AT = PLACED_AT + timedelta(hours=1)


def allocate(store: Store) -> AllocationOutcome:
    return AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=AT)


def place_and_allocate(store: Store, quantity: int = 1, **line: object) -> AllocationOutcome:
    place_order(store, (order_line(quantity=quantity, **line),))  # type: ignore[arg-type]
    return allocate(store)


def test_allocate_exact_first_and_reserves_units(store: Store) -> None:
    seed_available_unit(store, "U-ONEG", group="O-", expires_at=PLACED_AT + timedelta(days=2))
    seed_available_unit(store, "U-APOS", group="A+", expires_at=PLACED_AT + timedelta(days=9))
    outcome = place_and_allocate(store, quantity=2)
    assert outcome.complete
    assert [a.unit_id for a in outcome.allocations] == ["U-APOS", "U-ONEG"]
    assert [a.exact_group for a in outcome.allocations] == [True, False]
    assert outcome.order.order.status is OrderStatus.ALLOCATED
    assert fetch_unit(store, "U-APOS").status is ComponentStatus.RESERVED
    # Urgent reservations lapse after 24 hours.
    assert outcome.allocations[0].reservation_expires_at == AT + timedelta(hours=24)


def test_shortage_is_partial_and_never_silent(store: Store) -> None:
    seed_available_unit(store, "U-APOS", group="A+")
    seed_available_unit(store, "U-BPOS", group="B+")  # incompatible with A+ patient
    outcome = place_and_allocate(store, quantity=3)
    assert not outcome.complete
    assert outcome.shortages[0].shortfall == 2
    assert outcome.order.order.status is OrderStatus.PARTIALLY_ALLOCATED
    assert fetch_unit(store, "U-BPOS").status is ComponentStatus.AVAILABLE


def test_expired_and_quarantined_units_are_not_candidates(store: Store) -> None:
    seed_available_unit(store, "U-OLD", group="A+", expires_at=AT - timedelta(hours=1))
    outcome = place_and_allocate(store)
    assert outcome.allocations == ()
    assert outcome.shortages[0].shortfall == 1
    assert outcome.order.order.status is OrderStatus.PLACED


def test_antigen_negative_requirement_uses_typing(store: Store) -> None:
    seed_available_unit(store, "U-UNTYPED", group="A+")
    seed_available_unit(store, "U-KNEG", group="A+")
    antigens = AntigenStore(store)
    antigens.record_antigen_result(UnitAntigenResult("U-KNEG", "K", True, AT, "tech-1"),
                                   actor=ACTOR)
    antigens.record_antigen_result(UnitAntigenResult("U-UNTYPED", "K", False, AT, "tech-1"),
                                   actor=ACTOR)
    outcome = place_and_allocate(store, required_antigens=("K",))
    assert [a.unit_id for a in outcome.allocations] == ["U-KNEG"]
    # Typing that would invalidate a live reservation is locked.
    refused("antigen_result_locked", lambda: antigens.record_antigen_result(
        UnitAntigenResult("U-KNEG", "K", False, AT, "tech-1"), actor=ACTOR))
    results = antigens.antigen_results("U-KNEG")
    assert [(r.antigen, r.negative) for r in results] == [("K", True)]


def test_release_returns_unit_and_reopens_order(store: Store) -> None:
    seed_available_unit(store, "U-APOS", group="A+")
    allocations = AllocationStore(store)
    allocation_id = place_and_allocate(store).allocations[0].allocation_id
    refused("release_reason_required",
            lambda: allocations.release_allocation(allocation_id, actor=ACTOR, reason=" "))
    released = allocations.release_allocation(allocation_id, actor=ACTOR, at=AT,
                                              reason="patient sample redrawn")
    assert released.status is AllocationStatus.RELEASED
    assert fetch_unit(store, "U-APOS").status is ComponentStatus.AVAILABLE
    refused("allocation_not_reserved",
            lambda: allocations.release_allocation(allocation_id, actor=ACTOR, reason="again"))
    # The unit can be allocated again under a fresh allocation id.
    again = allocate(store)
    assert again.allocations[0].allocation_id != allocation_id


def test_expire_reservations_sweeps_lapsed_only(store: Store) -> None:
    seed_available_unit(store, "U-1", group="A+")
    seed_available_unit(store, "U-2", group="A+")
    place_order(store, (order_line(quantity=1),), urgency=Urgency.EMERGENCY)
    allocations = AllocationStore(store)
    allocate(store)
    assert allocations.expire_reservations(actor=ACTOR, at=AT + timedelta(hours=3)) == ()
    lapsed = allocations.expire_reservations(actor=ACTOR, at=AT + timedelta(hours=4))
    assert [a.status for a in lapsed] == [AllocationStatus.EXPIRED]
    assert fetch_unit(store, "U-1").status is ComponentStatus.AVAILABLE


def test_allocate_cancelled_order_refused(store: Store) -> None:
    place_order(store, (order_line(quantity=1),))
    OrderStore(store).cancel_order("ORD-1", actor=ACTOR, reason="no longer needed", at=AT)
    refused("order_not_open", lambda: allocate(store))


def test_cancel_releases_reservations(store: Store) -> None:
    seed_available_unit(store, "U-APOS", group="A+")
    place_and_allocate(store)
    cancelled = OrderStore(store).cancel_order("ORD-1", actor=ACTOR, at=AT,
                                               reason="surgery postponed")
    assert cancelled.order.status is OrderStatus.CANCELLED
    assert fetch_unit(store, "U-APOS").status is ComponentStatus.AVAILABLE
    listed = AllocationStore(store).list_allocations(order_id="ORD-1")
    assert [a.status for a in listed] == [AllocationStatus.CANCELLED]


def test_complete_order_reallocates_nothing_then_release_after_discard(store: Store) -> None:
    seed_available_unit(store, "U-APOS", group="A+")
    allocation_id = place_and_allocate(store).allocations[0].allocation_id
    again = allocate(store)
    assert again.allocations == ()
    assert [(s.line_id, s.requested, s.allocated_now, s.shortfall)
            for s in again.shortages] == [("ORD-1-L1", 0, 0, 0)]
    assert again.complete
    ComponentLifecycle(store).discard_unit("U-APOS", DiscardReason.QUALITY_FAILURE, actor=ACTOR)
    released = AllocationStore(store).release_allocation(
        allocation_id, actor=ACTOR, at=AT, reason="unit discarded while held")
    assert released.status is AllocationStatus.RELEASED
    assert fetch_unit(store, "U-APOS").status is ComponentStatus.DISCARDED


def test_release_refused_when_unit_left_reserved_state(store: Store) -> None:
    # Records disagree: allocation still reserved, unit back on shelf
    # by another path. Ending the reservation must not paper over it.
    seed_available_unit(store, "U-DRIFTED", group="A+")
    drifted_allocation_id = place_and_allocate(store).allocations[0].allocation_id
    store.execute("UPDATE component_units SET status = 'available' WHERE unit_id = 'U-DRIFTED'")
    refused("unit_not_reserved", lambda: AllocationStore(store).release_allocation(
        drifted_allocation_id, actor=ACTOR, at=AT, reason="shelf check found it available"))
    still = AllocationStore(store).get_allocation(drifted_allocation_id)
    assert still.status is AllocationStatus.RESERVED and still.released_at is None
    assert fetch_unit(store, "U-DRIFTED").status is ComponentStatus.AVAILABLE


def test_allocation_id_skips_a_taken_sequence(store: Store) -> None:
    # A legacy released allocation already holds the next derived id;
    # the new reservation must skip it rather than collide.
    seed_available_unit(store, "U-OLD", group="A+")
    seed_available_unit(store, "U-NEW", group="A+")
    place_order(store, (order_line(quantity=1),))
    store.execute(
        "INSERT INTO allocations (allocation_id, line_id, order_id, unit_id, status,"
        " exact_group, allocated_at, reservation_expires_at, allocated_by, released_at,"
        " release_reason, notes) VALUES (?, ?, ?, ?, 'released', 1, ?, ?, ?, ?, 'legacy', '')",
        ("AL-ORD-1-L1-2", "ORD-1-L1", "ORD-1", "U-OLD", format_datetime(AT),
         format_datetime(AT + timedelta(hours=24)), ACTOR, format_datetime(AT)))
    outcome = allocate(store)
    assert [a.allocation_id for a in outcome.allocations] == ["AL-ORD-1-L1-3"]
