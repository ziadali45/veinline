"""Order intake, listing, and cancellation."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import ACTOR, refused
from order_helpers import PLACED_AT, hospital_order, make_hospital, order_line, place_order
from veinline.blood import BloodGroup, ComponentType
from veinline.hospital_store import HospitalStore
from veinline.order_store import OrderStore
from veinline.orders import HospitalStatus, OrderStatus, Urgency
from veinline.store import Store


def test_place_order_persists_lines_and_audit(store: Store) -> None:
    detail = place_order(store, (order_line(quantity=2, required_antigens=("K",)),
                                 order_line("ORD-1-L2", component=ComponentType.PLASMA,
                                            patient_group=BloodGroup.AB_POS, quantity=1)))
    assert detail.order.status is OrderStatus.PLACED
    assert [line.quantity for line in detail.lines] == [2, 1]
    assert detail.lines[0].required_antigens == ("K",)
    assert detail.progress_for("ORD-1-L1").shortfall == 2
    actions = [row["action"] for row in store.audit_trail("hospital_order", "ORD-1")]
    assert actions == ["order.place"]


def test_place_order_unknown_or_suspended_hospital(store: Store) -> None:
    orders = OrderStore(store)
    refused("hospital_not_found",
            lambda: orders.place_order(hospital_order(), (order_line(),), actor=ACTOR))
    make_hospital(store)
    HospitalStore(store).transition_hospital("H-1", HospitalStatus.SUSPENDED, actor=ACTOR)
    refused("hospital_suspended",
            lambda: orders.place_order(hospital_order(), (order_line(),), actor=ACTOR))
    assert orders.list_orders() == ()


def test_duplicate_order_and_line_ids_refused_atomically(store: Store) -> None:
    place_order(store)
    orders = OrderStore(store)
    refused("duplicate_order",
            lambda: orders.place_order(hospital_order(), (order_line("ORD-1-L9"),), actor=ACTOR))
    refused("duplicate_order_line", lambda: orders.place_order(
        hospital_order("ORD-2"), (order_line(order_id="ORD-2"),), actor=ACTOR))
    # The failed second intake left no order row behind.
    refused("order_not_found", lambda: orders.get_order("ORD-2"))


def test_list_orders_filters_and_ordering(store: Store) -> None:
    place_order(store, order_id="ORD-1")
    orders = OrderStore(store)
    orders.place_order(hospital_order("ORD-2", urgency=Urgency.ROUTINE,
                                      required_by=PLACED_AT + timedelta(hours=4)),
                       (order_line("ORD-2-L1", order_id="ORD-2",
                                   required_by=PLACED_AT + timedelta(hours=3)),), actor=ACTOR)
    assert [order.order_id for order in orders.list_orders()] == ["ORD-2", "ORD-1"]
    urgent = orders.list_orders(urgency=Urgency.URGENT)
    assert [order.order_id for order in urgent] == ["ORD-1"]
    assert orders.list_orders(status=OrderStatus.ALLOCATED) == ()
    refused("hospital_not_found", lambda: orders.list_orders(hospital_id="H-9"))


def test_cancel_order_requires_reason_and_is_terminal(store: Store) -> None:
    place_order(store)
    orders = OrderStore(store)
    refused("cancel_reason_required", lambda: orders.cancel_order("ORD-1", actor=ACTOR, reason=" "))
    cancelled = orders.cancel_order("ORD-1", actor=ACTOR, reason="theatre list changed")
    assert cancelled.order.status is OrderStatus.CANCELLED
    refused("order_already_cancelled",
            lambda: orders.cancel_order("ORD-1", actor=ACTOR, reason="again"))
    # Refresh never resurrects a cancelled order.
    assert orders.refresh_status("ORD-1", actor=ACTOR).order.status is OrderStatus.CANCELLED


def test_get_missing_order_and_line(store: Store) -> None:
    orders = OrderStore(store)
    refused("order_not_found", lambda: orders.get_order("ORD-9"))
    refused("order_line_not_found", lambda: orders.get_line("ORD-9-L1"))


def test_progress_for_each_line_and_unknown_line(store: Store) -> None:
    detail = place_order(store, (order_line(quantity=2),
                                 order_line("ORD-1-L2", quantity=3)))
    assert detail.progress_for("ORD-1-L1").shortfall == 2
    assert detail.progress_for("ORD-1-L2").shortfall == 3
    with pytest.raises(KeyError, match="ORD-1-L9"):
        detail.progress_for("ORD-1-L9")
