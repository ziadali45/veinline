"""Transfer domain: lifecycle guards, FEFO picking, receipt, suggestions."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from conftest import NOW, refused
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.orders import Urgency
from veinline.placement import StockUnit
from veinline.transfers import (
    ReceiptReconciliation,
    SiteStockCell,
    SiteStockTarget,
    TransferRequest,
    TransferStatus,
    reconcile_receipt,
    require_receipt_moments,
    select_transfer_units,
    suggest_transfers,
    transfer_transition_refusal,
    validate_site_target,
    validate_transfer_request,
)

ARRIVAL = NOW + timedelta(hours=24)


def make_request(**changes: object) -> TransferRequest:
    request = TransferRequest(
        transfer_id="TR-1", from_location_id="NORTH", to_location_id="SOUTH",
        component_type=ComponentType.RED_CELLS, blood_group=BloodGroup.O_NEG, quantity=3,
        urgency=Urgency.URGENT, status=TransferStatus.REQUESTED, requested_at=NOW,
        requested_by="tech-1")
    return replace(request, **changes)  # type: ignore[arg-type]


def stock_unit(unit_id: str, *, days: float, status: ComponentStatus = ComponentStatus.AVAILABLE,
               location_id: str = "NORTH") -> StockUnit:
    return StockUnit(unit_id=unit_id, component_type=ComponentType.RED_CELLS,
                     blood_group=BloodGroup.O_NEG, status=status, volume_ml=280,
                     expires_at=NOW + timedelta(days=days), location_id=location_id)


def cell(location: str, available: int, target: int, *,
         component: ComponentType = ComponentType.RED_CELLS,
         group: BloodGroup = BloodGroup.O_NEG) -> SiteStockCell:
    return SiteStockCell(location, component, group, available, target)


def test_validate_request_normalises_and_keeps_fields() -> None:
    checked = validate_transfer_request(make_request(notes="  rebalance  "))
    assert checked.notes == "rebalance"
    assert checked.quantity == 3 and checked.urgency is Urgency.URGENT


def test_validate_request_refuses_same_site() -> None:
    refused("transfer_same_location",
            lambda: validate_transfer_request(make_request(to_location_id="NORTH")))


def test_validate_request_refuses_bad_quantity_and_blank_requester() -> None:
    refused("quantity_out_of_range", lambda: validate_transfer_request(make_request(quantity=0)))
    refused("blank_requested_by",
            lambda: validate_transfer_request(make_request(requested_by="  ")))


def test_validate_request_refuses_naive_moment() -> None:
    naive = datetime(2026, 12, 24, 9, 30)
    refused("naive_datetime", lambda: validate_transfer_request(make_request(requested_at=naive)))


def test_transition_table_allows_the_lifecycle() -> None:
    allowed = [
        (TransferStatus.REQUESTED, TransferStatus.APPROVED),
        (TransferStatus.REQUESTED, TransferStatus.CANCELLED),
        (TransferStatus.APPROVED, TransferStatus.PICKED),
        (TransferStatus.APPROVED, TransferStatus.CANCELLED),
        (TransferStatus.PICKED, TransferStatus.IN_TRANSIT),
        (TransferStatus.PICKED, TransferStatus.CANCELLED),
        (TransferStatus.IN_TRANSIT, TransferStatus.RECEIVED),
        (TransferStatus.IN_TRANSIT, TransferStatus.SHORT_RECEIVED),
    ]
    for current, target in allowed:
        assert transfer_transition_refusal(current, target) is None, (current, target)


def test_transition_table_refuses_skips_and_terminal_moves() -> None:
    refused_pairs = [
        (TransferStatus.REQUESTED, TransferStatus.PICKED),
        (TransferStatus.APPROVED, TransferStatus.IN_TRANSIT),
        (TransferStatus.IN_TRANSIT, TransferStatus.CANCELLED),
        (TransferStatus.RECEIVED, TransferStatus.CANCELLED),
        (TransferStatus.SHORT_RECEIVED, TransferStatus.RECEIVED),
        (TransferStatus.CANCELLED, TransferStatus.APPROVED),
    ]
    for current, target in refused_pairs:
        code = transfer_transition_refusal(current, target)
        assert code == "transfer_transition_forbidden", (current, target)
    assert transfer_transition_refusal(
        TransferStatus.PICKED, TransferStatus.PICKED) == "transfer_status_unchanged"


def test_open_statuses() -> None:
    assert [status.value for status in TransferStatus if status.is_open] == [
        "requested", "approved", "picked", "in_transit"]


def test_pick_is_fefo_with_unit_id_tiebreak() -> None:
    candidates = (stock_unit("U-3", days=10), stock_unit("U-1", days=10),
                  stock_unit("U-2", days=6), stock_unit("U-4", days=20))
    picked = select_transfer_units(candidates, quantity=3, arrival_at=ARRIVAL)
    assert [unit.unit_id for unit in picked] == ["U-2", "U-1", "U-3"]


def test_pick_excludes_units_short_on_arrival_shelf_life() -> None:
    # Arrival is NOW+24h; with a 72h minimum a unit must expire after
    # NOW+96h. Exactly at the deadline is not enough.
    boundary = StockUnit("U-EDGE", ComponentType.RED_CELLS, BloodGroup.O_NEG,
                         ComponentStatus.AVAILABLE, 280, ARRIVAL + timedelta(hours=72), "NORTH")
    inside = stock_unit("U-IN", days=4)
    just_inside = replace(inside, unit_id="U-JUST",
                          expires_at=ARRIVAL + timedelta(hours=72, seconds=1))
    picked = select_transfer_units((boundary, just_inside), quantity=1, arrival_at=ARRIVAL,
                                   min_shelf_hours=72)
    assert [unit.unit_id for unit in picked] == ["U-JUST"]


def test_pick_ignores_non_available_and_refuses_shortfall_exactly() -> None:
    candidates = (stock_unit("U-1", days=10),
                  stock_unit("U-2", days=10, status=ComponentStatus.RESERVED),
                  stock_unit("U-3", days=2))
    refused("insufficient_transfer_stock",
            lambda: select_transfer_units(candidates, quantity=2, arrival_at=ARRIVAL))


def test_pick_validates_shelf_minimum_range() -> None:
    refused("min_shelf_hours_out_of_range",
            lambda: select_transfer_units((), quantity=1, arrival_at=ARRIVAL, min_shelf_hours=-1))


def test_receipt_complete_when_every_unit_intact() -> None:
    result = reconcile_receipt(("U-1", "U-2"), received=("U-2", "U-1"), damaged=(), short=())
    assert result == ReceiptReconciliation(("U-1", "U-2"), (), ())
    assert result.is_complete and result.status is TransferStatus.RECEIVED


def test_receipt_short_or_damaged_closes_short_received() -> None:
    result = reconcile_receipt(("U-1", "U-2", "U-3"), received=("U-1",),
                               damaged=("U-3",), short=("U-2",))
    assert result.received == ("U-1",) and result.damaged == ("U-3",) and result.short == ("U-2",)
    assert not result.is_complete and result.status is TransferStatus.SHORT_RECEIVED


def test_receipt_refuses_unaccounted_foreign_and_conflicting_units() -> None:
    refused("receipt_incomplete",
            lambda: reconcile_receipt(("U-1", "U-2"), received=("U-1",), damaged=(), short=()))
    refused("unit_not_on_transfer",
            lambda: reconcile_receipt(("U-1",), received=("U-1", "U-9"), damaged=(), short=()))
    refused("conflicting_receipt_outcome",
            lambda: reconcile_receipt(("U-1",), received=("U-1",), damaged=("U-1",), short=()))
    refused("duplicate_receipt_unit",
            lambda: reconcile_receipt(("U-1",), received=("U-1", "U-1"), damaged=(), short=()))


def test_receipt_moments_must_not_run_backwards() -> None:
    require_receipt_moments(NOW, NOW)
    refused("receipt_before_pick", lambda: require_receipt_moments(NOW, NOW - timedelta(hours=1)))


def test_suggestions_move_exact_surplus_to_exact_shortage() -> None:
    suggestions = suggest_transfers((cell("NORTH", 9, 4), cell("SOUTH", 1, 6),
                                     cell("EAST", 4, 4)))
    assert len(suggestions) == 1
    move = suggestions[0]
    assert (move.from_location_id, move.to_location_id, move.quantity) == ("NORTH", "SOUTH", 5)
    assert (move.from_available, move.from_target) == (9, 4)
    assert (move.to_available, move.to_target) == (1, 6)


def test_suggestions_never_overshoot_either_target() -> None:
    # Surplus 2 against shortages 5 and 1: largest shortage first,
    # source keeps its target, second site gets nothing.
    suggestions = suggest_transfers((cell("NORTH", 6, 4), cell("SOUTH", 0, 5),
                                     cell("EAST", 3, 4)))
    assert [(move.to_location_id, move.quantity) for move in suggestions] == [("SOUTH", 2)]


def test_suggestions_split_one_shortage_across_sources() -> None:
    suggestions = suggest_transfers((cell("NORTH", 7, 4), cell("WEST", 5, 4),
                                     cell("SOUTH", 0, 4)))
    assert [(move.from_location_id, move.quantity) for move in suggestions] == [
        ("NORTH", 3), ("WEST", 1)]


def test_suggestions_keep_cells_separate_and_skip_balanced() -> None:
    suggestions = suggest_transfers((
        cell("NORTH", 9, 4), cell("SOUTH", 4, 4),
        cell("NORTH", 0, 2, group=BloodGroup.A_POS), cell("SOUTH", 5, 2, group=BloodGroup.A_POS),
        cell("NORTH", 3, 3, component=ComponentType.PLASMA),
        cell("SOUTH", 3, 3, component=ComponentType.PLASMA)))
    assert [(move.blood_group, move.from_location_id, move.to_location_id, move.quantity)
            for move in suggestions] == [(BloodGroup.A_POS, "SOUTH", "NORTH", 2)]


def test_suggestions_empty_when_no_surplus_meets_shortage() -> None:
    assert suggest_transfers((cell("NORTH", 0, 4), cell("SOUTH", 1, 4))) == ()
    assert suggest_transfers(()) == ()


def test_suggestions_refuse_duplicate_cells() -> None:
    refused("duplicate_site_stock_cell",
            lambda: suggest_transfers((cell("NORTH", 1, 2), cell("NORTH", 3, 2))))


def test_site_target_validation() -> None:
    target = SiteStockTarget(" NORTH ", ComponentType.PLASMA, BloodGroup.AB_POS, 0)
    assert validate_site_target(target).location_id == "NORTH"
    refused("target_units_out_of_range",
            lambda: validate_site_target(replace(target, target_units=-1)))


def test_cell_shortage_and_surplus_are_exact() -> None:
    assert (cell("NORTH", 2, 5).shortage, cell("NORTH", 2, 5).surplus) == (3, 0)
    assert (cell("NORTH", 7, 5).shortage, cell("NORTH", 7, 5).surplus) == (0, 2)
