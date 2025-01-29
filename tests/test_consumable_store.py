"""Store: receiving lots, listing them, and the movement ledger."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import ACTOR, refused
from consumables_helpers import make_lot
from veinline.consumable_store import ConsumableStore
from veinline.consumables import ConsumableItemType, LotStatus, MovementKind
from veinline.store import Store


@pytest.fixture()
def consumables(store: Store) -> ConsumableStore:
    return ConsumableStore(store)


def test_receive_books_lot_movement_and_audit(consumables: ConsumableStore,
                                              store: Store) -> None:
    received = consumables.receive_lot(make_lot(), actor=ACTOR, reason="delivery note 114")
    assert received.quantity == 40
    assert received.status is LotStatus.IN_STOCK
    movements = consumables.movements_for("LOT-1")
    assert [(m.movement_id, m.kind, m.quantity_delta, m.reason, m.actor) for m in movements] == [
        ("MOV-1", MovementKind.RECEIVE, 40, "delivery note 114", ACTOR)]
    trail = store.audit_trail("reagent_lot", "LOT-1")
    assert [row["action"] for row in trail] == ["reagent_lot.receive"]
    assert trail[0]["detail"] == "receive +40 -> 40: delivery note 114"


def test_receive_quarantined_lot_is_held_not_issuable(consumables: ConsumableStore) -> None:
    held = consumables.receive_lot(make_lot(status=LotStatus.QUARANTINED), actor=ACTOR)
    assert held.status is LotStatus.QUARANTINED
    assert not held.issuable_on(date(2026, 12, 24))


def test_receive_refuses_expired_delivery_and_terminal_status(
        consumables: ConsumableStore) -> None:
    refused("lot_expired_on_receipt", lambda: consumables.receive_lot(
        make_lot(expiry_date=date(2026, 12, 19)), actor=ACTOR))
    refused("lot_must_start_received", lambda: consumables.receive_lot(
        make_lot(quantity=0, status=LotStatus.EXHAUSTED), actor=ACTOR))
    assert consumables.list_lots() == ()


def test_duplicate_lot_id_and_number_are_refused(consumables: ConsumableStore) -> None:
    consumables.receive_lot(make_lot(), actor=ACTOR)
    refused("duplicate_lot", lambda: consumables.receive_lot(
        make_lot(lot_number="BAG-2026-999"), actor=ACTOR))
    refused("duplicate_lot_number", lambda: consumables.receive_lot(make_lot("LOT-2"), actor=ACTOR))
    other_item = consumables.receive_lot(
        make_lot("LOT-3", item_type=ConsumableItemType.FILTER), actor=ACTOR)
    assert other_item.lot_number == "BAG-2026-114"


def test_receive_with_par_level_records_policy_and_audit(consumables: ConsumableStore,
                                                          store: Store) -> None:
    consumables.receive_lot(make_lot(), actor=ACTOR, par_level=50)
    row = store.query_one("SELECT par_level FROM consumable_par_levels WHERE item_type = 'bag'")
    assert row is not None and row["par_level"] == 50
    trail = store.audit_trail("consumable_par_level", "bag")
    assert [entry["action"] for entry in trail] == ["consumable.par_set"]
    refused("par_level_out_of_range", lambda: consumables.receive_lot(
        make_lot("LOT-2", lot_number="BAG-2026-115"), actor=ACTOR, par_level=-1))


def test_list_lots_orders_by_expiry_and_filters(consumables: ConsumableStore) -> None:
    consumables.receive_lot(make_lot("LOT-2", lot_number="BAG-2",
                                     expiry_date=date(2027, 6, 30)), actor=ACTOR)
    consumables.receive_lot(make_lot("LOT-1", lot_number="BAG-1",
                                     expiry_date=date(2027, 1, 31)), actor=ACTOR)
    consumables.receive_lot(make_lot("LOT-3", lot_number="FIL-1",
                                     item_type=ConsumableItemType.FILTER,
                                     status=LotStatus.QUARANTINED), actor=ACTOR)
    assert [lot.lot_id for lot in consumables.list_lots()] == ["LOT-1", "LOT-2", "LOT-3"]
    bags = consumables.list_lots(item_type=ConsumableItemType.BAG)
    assert [lot.lot_id for lot in bags] == ["LOT-1", "LOT-2"]
    held = consumables.list_lots(status=LotStatus.QUARANTINED)
    assert [lot.lot_id for lot in held] == ["LOT-3"]


def test_unknown_lot_and_blank_actor_are_refused(consumables: ConsumableStore) -> None:
    refused("lot_not_found", lambda: consumables.get_lot("LOT-404"))
    refused("lot_not_found", lambda: consumables.movements_for("LOT-404"))
    refused("blank_actor", lambda: consumables.receive_lot(make_lot(), actor=" "))
