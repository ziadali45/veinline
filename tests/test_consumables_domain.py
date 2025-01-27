"""Domain: reagent lot, movement, FEFO, and par-level rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

import pytest

from conftest import refused
from consumables_helpers import RECEIVED, make_lot
from veinline.consumables import (
    ConsumableItemType,
    LotStatus,
    MovementKind,
    ParLevel,
    StockMovement,
    StorageBand,
    assess_low_stock,
    fefo_order,
    plan_fefo_issue,
    status_after_movement,
    validate_lot,
    validate_movement,
    validate_par_level,
)

ON = date(2026, 12, 24)


def test_item_type_and_status_parse_with_short_field_codes() -> None:
    assert ConsumableItemType.parse("screening-kit") is ConsumableItemType.SCREENING_KIT
    assert LotStatus.parse("in stock") is LotStatus.IN_STOCK
    assert StorageBand.parse("refrigerated") is StorageBand.REFRIGERATED
    refused("unknown_item_type", lambda: ConsumableItemType.parse("gloves"))
    refused("unknown_lot_status", lambda: LotStatus.parse("lost"))


def test_lot_normalises_number_and_keeps_band() -> None:
    checked = validate_lot(make_lot(lot_number="  BAG-2026-114  ",
                                    storage_band=StorageBand.FROZEN))
    assert checked.lot_number == "BAG-2026-114"
    assert checked.storage_band is StorageBand.FROZEN


@pytest.mark.parametrize(("quantity", "status"), [
    (0, LotStatus.IN_STOCK), (0, LotStatus.QUARANTINED), (0, LotStatus.EXPIRED),
    (5, LotStatus.EXHAUSTED)])
def test_quantity_and_status_must_agree(quantity: int, status: LotStatus) -> None:
    refused("lot_quantity_status_mismatch",
            lambda: validate_lot(make_lot(quantity=quantity, status=status)))


def test_lot_refuses_blank_number_naive_receipt_and_huge_quantity() -> None:
    refused("blank_lot_number", lambda: validate_lot(make_lot(lot_number=" ")))
    refused("naive_datetime",
            lambda: validate_lot(make_lot(received_at=datetime(2026, 12, 20, 8, 0))))
    refused("quantity_out_of_range", lambda: validate_lot(make_lot(quantity=1_000_001)))


def test_expiry_date_itself_is_still_issuable() -> None:
    lot = make_lot(expiry_date=ON)
    assert not lot.is_expired_on(ON)
    assert lot.issuable_on(ON)
    assert lot.effective_status(date(2026, 12, 25)) is LotStatus.EXPIRED
    assert not lot.issuable_on(date(2026, 12, 25))


def test_quarantined_lot_is_never_issuable_or_aged() -> None:
    held = make_lot(status=LotStatus.QUARANTINED, expiry_date=date(2026, 12, 1))
    assert held.effective_status(ON) is LotStatus.QUARANTINED
    assert not held.issuable_on(ON)


def movement(kind: MovementKind, delta: int, **changes: object) -> StockMovement:
    base = StockMovement(movement_id="M-1", lot_id="LOT-1", kind=kind, quantity_delta=delta,
                         reason="", session_id=None, occurred_at=RECEIVED, actor="tech-1")
    return replace(base, **changes)  # type: ignore[arg-type]


def test_movement_signs_follow_the_kind() -> None:
    assert validate_movement(movement(MovementKind.RECEIVE, 40)).quantity_delta == 40
    assert validate_movement(movement(MovementKind.ADJUST, -3, reason="stocktake"))
    refused("movement_sign_mismatch", lambda: validate_movement(movement(MovementKind.ISSUE, 3)))
    refused("movement_sign_mismatch",
            lambda: validate_movement(movement(MovementKind.RECEIVE, -3)))
    refused("zero_stock_movement", lambda: validate_movement(movement(MovementKind.ADJUST, 0)))


def test_issue_names_a_session_and_only_issue_does() -> None:
    issued = validate_movement(movement(MovementKind.ISSUE, -5, session_id="S-1"))
    assert issued.session_id == "S-1"
    refused("issue_session_required",
            lambda: validate_movement(movement(MovementKind.ISSUE, -5)))
    refused("session_on_non_issue_movement",
            lambda: validate_movement(movement(MovementKind.WASTE, -5, reason="torn",
                                               session_id="S-1")))


@pytest.mark.parametrize("kind", [MovementKind.WASTE, MovementKind.ADJUST])
def test_waste_and_adjust_require_a_reason(kind: MovementKind) -> None:
    refused("movement_reason_required", lambda: validate_movement(movement(kind, -2)))
    assert validate_movement(movement(kind, -2, reason="  dropped  ")).reason == "dropped"


def test_fefo_orders_issuable_lots_by_expiry_then_id() -> None:
    late = make_lot("LOT-9", expiry_date=date(2027, 6, 30))
    early_b = make_lot("LOT-2", expiry_date=date(2027, 1, 31))
    early_a = make_lot("LOT-1", expiry_date=date(2027, 1, 31))
    held = make_lot("LOT-0", expiry_date=date(2027, 1, 15), status=LotStatus.QUARANTINED)
    ordered = fefo_order((late, early_b, held, early_a), ON)
    assert [lot.lot_id for lot in ordered] == ["LOT-1", "LOT-2", "LOT-9"]


def test_fefo_plan_splits_across_lots_and_stops_when_filled() -> None:
    first = make_lot("LOT-1", quantity=10, expiry_date=date(2027, 1, 31))
    second = make_lot("LOT-2", quantity=10, expiry_date=date(2027, 3, 31))
    third = make_lot("LOT-3", quantity=10, expiry_date=date(2027, 6, 30))
    plan = plan_fefo_issue((third, first, second), 15, ON)
    assert [(lot.lot_id, take) for lot, take in plan] == [("LOT-1", 10), ("LOT-2", 5)]


def test_fefo_plan_refuses_expired_cover_distinctly() -> None:
    fresh = make_lot("LOT-1", quantity=4)
    stale = make_lot("LOT-2", quantity=30, expiry_date=date(2026, 12, 1))
    refused("expired_lot_cannot_issue", lambda: plan_fefo_issue((fresh, stale), 10, ON))
    refused("insufficient_consumable_stock", lambda: plan_fefo_issue((fresh, stale), 40, ON))
    refused("quantity_out_of_range", lambda: plan_fefo_issue((fresh,), 0, ON))


@pytest.mark.parametrize(("status", "quantity", "expected"), [
    (LotStatus.IN_STOCK, 0, LotStatus.EXHAUSTED),
    (LotStatus.QUARANTINED, 0, LotStatus.EXHAUSTED),
    (LotStatus.QUARANTINED, 7, LotStatus.QUARANTINED),
    (LotStatus.EXPIRED, 7, LotStatus.EXPIRED),
    (LotStatus.EXHAUSTED, 7, LotStatus.IN_STOCK),
    (LotStatus.IN_STOCK, 7, LotStatus.IN_STOCK)])
def test_status_after_movement(status: LotStatus, quantity: int, expected: LotStatus) -> None:
    lot = make_lot(status=status, quantity=9,
                   expiry_date=date(2026, 12, 1) if status is LotStatus.EXPIRED
                   else date(2027, 6, 30))
    assert status_after_movement(lot, quantity, ON) is expected


def test_low_stock_assesses_only_par_managed_items() -> None:
    pars = (ParLevel(ConsumableItemType.BAG, 50), ParLevel(ConsumableItemType.FILTER, 10))
    lines = assess_low_stock(pars, {ConsumableItemType.BAG: 35, ConsumableItemType.FILTER: 12})
    assert [(line.item_type, line.available, line.deficit, line.is_low) for line in lines] == [
        (ConsumableItemType.BAG, 35, 15, True), (ConsumableItemType.FILTER, 12, 0, False)]
    assert assess_low_stock((), {ConsumableItemType.BAG: 0}) == ()


def test_par_level_range_is_enforced() -> None:
    assert validate_par_level(ParLevel(ConsumableItemType.BAG, 0)).par_level == 0
    refused("par_level_out_of_range",
            lambda: validate_par_level(ParLevel(ConsumableItemType.BAG, -1)))
