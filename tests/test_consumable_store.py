"""Store: receiving lots, listing them, and the movement ledger."""

from __future__ import annotations

from datetime import date, datetime, timezone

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


AT = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)


def seed_session(store: Store, session_id: str = "S-1", status: str = "open") -> None:
    store.execute(
        "INSERT INTO collection_sessions (session_id, site_name, session_date, starts_at,"
        " ends_at, capacity, status, lead_actor) VALUES (?, 'North Hall', '2026-12-24',"
        " '2026-12-24T09:00:00+00:00', '2026-12-24T17:00:00+00:00', 40, ?, ?)",
        (session_id, status, ACTOR))


def stocked(consumables: ConsumableStore, store: Store) -> None:
    seed_session(store)
    consumables.receive_lot(make_lot("LOT-1", lot_number="BAG-1", quantity=10,
                                     expiry_date=date(2027, 1, 31)), actor=ACTOR)
    consumables.receive_lot(make_lot("LOT-2", lot_number="BAG-2", quantity=10,
                                     expiry_date=date(2027, 6, 30)), actor=ACTOR)


def test_issue_to_session_draws_fefo_and_ledgers_each_lot(
        consumables: ConsumableStore, store: Store) -> None:
    stocked(consumables, store)
    movements = consumables.issue_to_session(ConsumableItemType.BAG, 15, "S-1",
                                             actor=ACTOR, at=AT)
    assert [(m.movement_id, m.lot_id, m.quantity_delta, m.session_id) for m in movements] == [
        ("MOV-3", "LOT-1", -10, "S-1"), ("MOV-4", "LOT-2", -5, "S-1")]
    first, second = consumables.get_lot("LOT-1"), consumables.get_lot("LOT-2")
    assert (first.quantity, first.status) == (0, LotStatus.EXHAUSTED)
    assert (second.quantity, second.status) == (5, LotStatus.IN_STOCK)
    trail = store.audit_trail("reagent_lot", "LOT-2")
    assert trail[-1]["detail"] == "issue -5 -> 5 for session S-1"


def test_issue_refuses_unknown_and_closed_sessions(consumables: ConsumableStore,
                                                   store: Store) -> None:
    stocked(consumables, store)
    seed_session(store, "S-2", status="closed")
    refused("session_not_found", lambda: consumables.issue_to_session(
        ConsumableItemType.BAG, 1, "S-404", actor=ACTOR, at=AT))
    refused("session_not_open_for_issue", lambda: consumables.issue_to_session(
        ConsumableItemType.BAG, 1, "S-2", actor=ACTOR, at=AT))
    assert consumables.get_lot("LOT-1").quantity == 10


def test_issue_never_draws_on_expired_or_quarantined_lots(
        consumables: ConsumableStore, store: Store) -> None:
    seed_session(store)
    consumables.receive_lot(make_lot("LOT-1", lot_number="BAG-1", quantity=30,
                                     expiry_date=date(2026, 12, 31)), actor=ACTOR)
    consumables.receive_lot(make_lot("LOT-2", lot_number="BAG-2", quantity=30,
                                     status=LotStatus.QUARANTINED), actor=ACTOR)
    later = datetime(2027, 1, 5, 9, 30, tzinfo=timezone.utc)
    refused("expired_lot_cannot_issue", lambda: consumables.issue_to_session(
        ConsumableItemType.BAG, 10, "S-1", actor=ACTOR, at=later))
    assert consumables.get_lot("LOT-1").quantity == 30


def test_waste_writes_off_with_reason_and_exhausts(consumables: ConsumableStore) -> None:
    consumables.receive_lot(make_lot(quantity=6), actor=ACTOR)
    movement = consumables.waste_lot("LOT-1", 6, actor=ACTOR, at=AT, reason="torn packaging")
    assert movement.quantity_delta == -6
    lot = consumables.get_lot("LOT-1")
    assert (lot.quantity, lot.status) == (0, LotStatus.EXHAUSTED)
    refused("waste_exceeds_on_hand",
            lambda: consumables.waste_lot("LOT-1", 1, actor=ACTOR, at=AT, reason="more"))
    refused("movement_reason_required",
            lambda: consumables.waste_lot("LOT-1", 1, actor=ACTOR, at=AT, reason=" "))


def test_adjust_corrects_both_ways_but_not_below_zero(consumables: ConsumableStore) -> None:
    consumables.receive_lot(make_lot(quantity=6), actor=ACTOR)
    consumables.adjust_lot("LOT-1", -2, actor=ACTOR, at=AT, reason="stocktake")
    assert consumables.get_lot("LOT-1").quantity == 4
    consumables.adjust_lot("LOT-1", 3, actor=ACTOR, at=AT, reason="found in store room")
    assert consumables.get_lot("LOT-1").quantity == 7
    refused("adjustment_below_zero",
            lambda: consumables.adjust_lot("LOT-1", -8, actor=ACTOR, at=AT, reason="stocktake"))
    refused("zero_stock_movement",
            lambda: consumables.adjust_lot("LOT-1", 0, actor=ACTOR, at=AT, reason="stocktake"))


def test_adjust_revives_exhausted_lot_but_not_quarantine(consumables: ConsumableStore) -> None:
    consumables.receive_lot(make_lot(quantity=2), actor=ACTOR)
    consumables.waste_lot("LOT-1", 2, actor=ACTOR, at=AT, reason="dropped")
    consumables.adjust_lot("LOT-1", 1, actor=ACTOR, at=AT, reason="one survived")
    revived = consumables.get_lot("LOT-1")
    assert (revived.quantity, revived.status) == (1, LotStatus.IN_STOCK)
    consumables.receive_lot(make_lot("LOT-2", lot_number="BAG-2", quantity=5,
                                     status=LotStatus.QUARANTINED), actor=ACTOR)
    consumables.adjust_lot("LOT-2", -1, actor=ACTOR, at=AT, reason="stocktake")
    assert consumables.get_lot("LOT-2").status is LotStatus.QUARANTINED


def test_low_stock_counts_only_issuable_against_par(consumables: ConsumableStore) -> None:
    consumables.receive_lot(make_lot("LOT-1", lot_number="BAG-1", quantity=35),
                            actor=ACTOR, par_level=50)
    consumables.receive_lot(make_lot("LOT-2", lot_number="BAG-2", quantity=40,
                                     status=LotStatus.QUARANTINED), actor=ACTOR)
    consumables.receive_lot(make_lot("LOT-3", lot_number="FIL-1",
                                     item_type=ConsumableItemType.FILTER, quantity=3),
                            actor=ACTOR, par_level=10)
    lines = consumables.low_stock_report(date(2026, 12, 24))
    assert [(line.item_type, line.par_level, line.available, line.deficit) for line in lines] == [
        (ConsumableItemType.BAG, 50, 35, 15), (ConsumableItemType.FILTER, 10, 3, 7)]
    assert all(line.is_low for line in lines)


def test_low_stock_ignores_expired_and_unmanaged_items(consumables: ConsumableStore) -> None:
    consumables.receive_lot(make_lot(quantity=60, expiry_date=date(2026, 12, 31)),
                            actor=ACTOR, par_level=50)
    assert consumables.low_stock_report(date(2026, 12, 31))[0].available == 60
    expired_line = consumables.low_stock_report(date(2027, 1, 1))[0]
    assert (expired_line.available, expired_line.deficit) == (0, 50)
