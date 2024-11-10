"""Issue persistence: atomic checks and partial fulfilment."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, refused
from order_helpers import PLACED_AT, order_line, place_order, seed_available_unit
from veinline.allocation import AllocationStatus
from veinline.allocation_store import AllocationStore
from veinline.component_lifecycle import ComponentLifecycle
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus, DiscardReason
from veinline.crossmatch import CrossmatchResult
from veinline.crossmatch_store import CrossmatchStore
from veinline.issue_store import IssueOutcome, IssueStore
from veinline.orders import OrderStatus
from veinline.store import Store

AT = PLACED_AT + timedelta(hours=2)


def crossmatched_order(store: Store, quantity: int = 2) -> tuple[str, ...]:
    for index in range(quantity):
        seed_available_unit(store, f"U-{index + 1}", group="A+")
    place_order(store, (order_line(quantity=quantity),))
    outcome = AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=AT)
    for allocation in outcome.allocations:
        CrossmatchStore(store).record_crossmatch(allocation.allocation_id, performed_at=AT,
                                                 result=CrossmatchResult.COMPATIBLE,
                                                 performed_by="tech-1", actor=ACTOR, now=AT)
    return tuple(allocation.allocation_id for allocation in outcome.allocations)


def issue(store: Store, issue_id: str, **kwargs: object) -> IssueOutcome:
    return IssueStore(store).issue_order("ORD-1", actor=ACTOR, at=AT, issue_id=issue_id,
                                         **kwargs)  # type: ignore[arg-type]


def test_issue_moves_units_and_completes_order_status(store: Store) -> None:
    crossmatched_order(store)
    outcome = issue(store, "ISS-1")
    assert outcome.order.order.status is OrderStatus.ISSUED
    assert [a.status for a in outcome.allocations] == [AllocationStatus.ISSUED] * 2
    assert fetch_unit(store, "U-1").status is ComponentStatus.ISSUED
    assert fetch_unit(store, "U-1").location_id is None
    assert [a.unit_id for a in IssueStore(store).issue_units("ISS-1")] == ["U-1", "U-2"]


def test_partial_issue_is_explicit(store: Store) -> None:
    allocation_ids = crossmatched_order(store)
    issues = IssueStore(store)
    first = issue(store, "ISS-1", allocation_ids=allocation_ids[:1])
    assert first.order.order.status is OrderStatus.PARTIALLY_ISSUED
    second = issue(store, "ISS-2")
    assert second.order.order.status is OrderStatus.ISSUED
    assert [note.issue_id for note in issues.list_issues(order_id="ORD-1")] == ["ISS-1", "ISS-2"]


def test_issue_without_crossmatch_blocked_atomically(store: Store) -> None:
    seed_available_unit(store, "U-1", group="A+")
    place_order(store, (order_line(quantity=1),))
    AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=AT)
    refused("crossmatch_required",
            lambda: IssueStore(store).issue_order("ORD-1", actor=ACTOR, at=AT))
    assert fetch_unit(store, "U-1").status is ComponentStatus.RESERVED
    assert IssueStore(store).list_issues() == ()


def test_issue_after_reservation_lapse_blocked(store: Store) -> None:
    crossmatched_order(store, quantity=1)
    refused("reservation_expired", lambda: IssueStore(store).issue_order(
        "ORD-1", actor=ACTOR, at=AT + timedelta(hours=25)))


def test_issue_nothing_reserved_and_unknown_allocation(store: Store) -> None:
    place_order(store, (order_line(quantity=1),))
    issues = IssueStore(store)
    refused("nothing_to_issue", lambda: issues.issue_order("ORD-1", actor=ACTOR, at=AT))
    refused("allocation_not_reserved", lambda: issues.issue_order(
        "ORD-1", actor=ACTOR, at=AT, allocation_ids=("AL-nope-1",)))
    refused("issue_not_found", lambda: issues.get_issue("ISS-9"))


def test_issue_duplicate_allocation_ids_refused(store: Store) -> None:
    allocation_ids = crossmatched_order(store, quantity=1)
    refused("duplicate_allocation", lambda: issue(
        store, "ISS-1", allocation_ids=(allocation_ids[0], allocation_ids[0])))
    assert IssueStore(store).list_issues() == ()


def test_issue_unit_discarded_while_reserved_refused(store: Store) -> None:
    seed_available_unit(store, "U-1", group="A+")
    place_order(store, (order_line(quantity=1),))
    AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=AT)
    ComponentLifecycle(store).discard_unit("U-1", DiscardReason.BAG_DAMAGE, actor=ACTOR)
    refused("unit_not_reserved",
            lambda: IssueStore(store).issue_order("ORD-1", actor=ACTOR, at=AT))
    assert fetch_unit(store, "U-1").status is ComponentStatus.DISCARDED
