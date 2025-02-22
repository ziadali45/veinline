"""Transfer store: picking, dispatch, receipt reconciliation."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from inventory_helpers import add_location, fridge
from test_transfer_store import audit_actions
from transfer_helpers import approved, dispatched, picked, request, seed_sites, stock
from veinline.blood import BloodGroup
from veinline.components import ComponentStatus
from veinline.locations import LocationKind
from veinline.placement_store import PlacementStore
from veinline.store import Store
from veinline.transfer_store import TransferStore
from veinline.transfers import TransferStatus, TransferUnitOutcome

ARRIVAL = NOW + timedelta(hours=24)


def unit_state(store: Store, unit_id: str) -> tuple[str, str | None]:
    row = store.query_one(
        "SELECT status, location_id FROM component_units WHERE unit_id = ?", (unit_id,))
    assert row is not None
    return str(row["status"]), None if row["location_id"] is None else str(row["location_id"])


def test_pick_reserves_fefo_units_at_source(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-LATE", days=20)
    stock(store, "U-EARLY", days=8)
    stock(store, "U-MID", days=12)
    stock(store, "U-OTHER-GROUP", days=6, group=BloodGroup.A_POS)
    stock(store, "U-AT-SOUTH", "SOUTH", days=6)
    result = picked(store, quantity=2)
    assert result.status is TransferStatus.PICKED and result.picked_at == NOW
    units = TransferStore(store).transfer_units("TR-1")
    assert [unit.unit_id for unit in units] == ["U-EARLY", "U-MID"]
    assert all(unit.outcome is TransferUnitOutcome.PICKED for unit in units)
    assert unit_state(store, "U-EARLY") == (ComponentStatus.RESERVED.value, "NORTH")
    assert unit_state(store, "U-LATE") == (ComponentStatus.AVAILABLE.value, "NORTH")
    assert audit_actions(store) == ["transfer.request", "transfer.approve", "transfer.pick"]


def test_pick_skips_units_too_short_dated_on_arrival(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-SHORT", days=3)  # 72h left at pick, 48h on arrival
    stock(store, "U-LONG", days=10)
    picked(store, quantity=1)
    assert [unit.unit_id for unit in TransferStore(store).transfer_units("TR-1")] == ["U-LONG"]
    assert unit_state(store, "U-SHORT")[0] == ComponentStatus.AVAILABLE.value


def test_pick_with_lower_shelf_minimum_takes_short_dated_unit(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-SHORT", days=3)
    approved(store, quantity=1)
    TransferStore(store).pick_transfer("TR-1", actor=ACTOR, at=NOW, arrival_at=ARRIVAL,
                                       min_shelf_hours=24)
    assert [unit.unit_id for unit in TransferStore(store).transfer_units("TR-1")] == ["U-SHORT"]


def test_pick_refuses_partial_and_leaves_stock_untouched(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    approved(store, quantity=2)
    refused("insufficient_transfer_stock", lambda: TransferStore(store).pick_transfer(
        "TR-1", actor=ACTOR, at=NOW, arrival_at=ARRIVAL))
    assert unit_state(store, "U-1")[0] == ComponentStatus.AVAILABLE.value
    assert TransferStore(store).get_transfer("TR-1").status is TransferStatus.APPROVED
    assert TransferStore(store).transfer_units("TR-1") == ()


def test_pick_requires_approved_and_sane_arrival(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    request(store, quantity=1)
    refused("transfer_transition_forbidden", lambda: TransferStore(store).pick_transfer(
        "TR-1", actor=ACTOR, at=NOW, arrival_at=ARRIVAL))
    refused("arrival_before_pick", lambda: TransferStore(store).pick_transfer(
        "TR-1", actor=ACTOR, at=NOW, arrival_at=NOW - timedelta(hours=1)))


def test_cancel_after_pick_releases_units_to_source_shelf(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    stock(store, "U-2", days=11)
    picked(store, quantity=2)
    cancelled = TransferStore(store).cancel_transfer(
        "TR-1", actor=ACTOR, reason="courier cancelled", at=NOW + timedelta(hours=1))
    assert cancelled.status is TransferStatus.CANCELLED
    assert unit_state(store, "U-1") == (ComponentStatus.AVAILABLE.value, "NORTH")
    assert unit_state(store, "U-2") == (ComponentStatus.AVAILABLE.value, "NORTH")
    outcomes = [unit.outcome for unit in TransferStore(store).transfer_units("TR-1")]
    assert outcomes == [TransferUnitOutcome.RELEASED, TransferUnitOutcome.RELEASED]


def test_dispatch_moves_reserved_units_into_box_with_movements(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    stock(store, "U-2", days=11)
    result = dispatched(store, quantity=2)
    assert result.status is TransferStatus.IN_TRANSIT
    assert result.box_location_id == "BOX-1"
    assert result.dispatched_at == NOW + timedelta(hours=1)
    assert unit_state(store, "U-1") == (ComponentStatus.RESERVED.value, "BOX-1")
    history = PlacementStore(store).unit_location_history("U-1")
    assert [(move.from_location_id, move.to_location_id, move.reason) for move in history] == [
        (None, "NORTH", "released"), ("NORTH", "BOX-1", "transfer TR-1 dispatch")]
    assert audit_actions(store)[-1] == "transfer.dispatch"
    refused("transfer_transition_forbidden", lambda: TransferStore(store).cancel_transfer(
        "TR-1", actor=ACTOR, reason="too late", at=NOW + timedelta(hours=2)))


def test_dispatch_refuses_wrong_box_kind_band_and_capacity(store: Store) -> None:
    seed_sites(store)
    add_location(store, "BOX-SMALL", LocationKind.TRANSPORT_BOX, band=(2.0, 6.0), capacity=1)
    add_location(store, "BOX-WARM", LocationKind.TRANSPORT_BOX, band=(20.0, 24.0), capacity=10)
    stock(store, "U-1", days=10)
    stock(store, "U-2", days=11)
    picked(store, quantity=2)
    transfers = TransferStore(store)
    refused("not_a_transport_box", lambda: transfers.dispatch_transfer(
        "TR-1", "SOUTH", actor=ACTOR, at=NOW))
    refused("band_not_contained", lambda: transfers.dispatch_transfer(
        "TR-1", "BOX-WARM", actor=ACTOR, at=NOW))
    refused("box_over_capacity", lambda: transfers.dispatch_transfer(
        "TR-1", "BOX-SMALL", actor=ACTOR, at=NOW))
    refused("location_not_found", lambda: transfers.dispatch_transfer(
        "TR-1", "BOX-404", actor=ACTOR, at=NOW))
    assert unit_state(store, "U-1") == (ComponentStatus.RESERVED.value, "NORTH")


def test_dispatch_requires_picked_status(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    approved(store, quantity=1)
    refused("transfer_transition_forbidden", lambda: TransferStore(store).dispatch_transfer(
        "TR-1", "BOX-1", actor=ACTOR, at=NOW))


def test_receive_intact_units_become_destination_stock(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    stock(store, "U-2", days=11)
    dispatched(store, quantity=2)
    result, outcome = TransferStore(store).receive_transfer(
        "TR-1", actor="south-tech", received=("U-2", "U-1"), at=NOW + timedelta(hours=6))
    assert result.status is TransferStatus.RECEIVED
    assert result.received_at == NOW + timedelta(hours=6)
    assert outcome.is_complete and outcome.received == ("U-1", "U-2")
    assert unit_state(store, "U-1") == (ComponentStatus.AVAILABLE.value, "SOUTH")
    units = TransferStore(store).transfer_units("TR-1")
    assert [unit.outcome for unit in units] == [TransferUnitOutcome.RECEIVED] * 2
    assert all(unit.received_at == NOW + timedelta(hours=6) for unit in units)
    history = PlacementStore(store).unit_location_history("U-2")
    assert (history[-1].from_location_id, history[-1].to_location_id) == ("BOX-1", "SOUTH")
    assert audit_actions(store)[-1] == "transfer.receive"


def test_receive_damaged_to_quarantine_and_short_unplaced(store: Store) -> None:
    seed_sites(store)
    for index, days in enumerate((10, 11, 12), start=1):
        stock(store, f"U-{index}", days=days)
    dispatched(store, quantity=3)
    result, outcome = TransferStore(store).receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1",), damaged=("U-2",), short=("U-3",),
        at=NOW + timedelta(hours=6), quarantine_location_id="QUAR-1")
    assert result.status is TransferStatus.SHORT_RECEIVED
    assert (outcome.received, outcome.damaged, outcome.short) == (("U-1",), ("U-2",), ("U-3",))
    assert unit_state(store, "U-1") == (ComponentStatus.AVAILABLE.value, "SOUTH")
    assert unit_state(store, "U-2") == (ComponentStatus.QUARANTINED.value, "QUAR-1")
    assert unit_state(store, "U-3") == (ComponentStatus.QUARANTINED.value, None)
    outcomes = {unit.unit_id: unit.outcome for unit in TransferStore(store).transfer_units("TR-1")}
    assert outcomes == {"U-1": TransferUnitOutcome.RECEIVED,
                        "U-2": TransferUnitOutcome.DAMAGED,
                        "U-3": TransferUnitOutcome.SHORT}


def test_receive_refuses_incomplete_or_foreign_accounting(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    stock(store, "U-2", days=11)
    dispatched(store, quantity=2)
    transfers = TransferStore(store)
    refused("receipt_incomplete", lambda: transfers.receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1",), at=NOW + timedelta(hours=6)))
    refused("unit_not_on_transfer", lambda: transfers.receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1", "U-9"), at=NOW + timedelta(hours=6)))
    assert unit_state(store, "U-1") == (ComponentStatus.RESERVED.value, "BOX-1")
    assert transfers.get_transfer("TR-1").status is TransferStatus.IN_TRANSIT


def test_receive_damaged_requires_quarantine_store(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    dispatched(store, quantity=1)
    transfers = TransferStore(store)
    refused("quarantine_location_required", lambda: transfers.receive_transfer(
        "TR-1", actor=ACTOR, damaged=("U-1",), at=NOW + timedelta(hours=6)))
    refused("not_a_quarantine_store", lambda: transfers.receive_transfer(
        "TR-1", actor=ACTOR, damaged=("U-1",), at=NOW + timedelta(hours=6),
        quarantine_location_id="SOUTH"))


def test_receive_refuses_before_dispatch_and_wrong_status(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=10)
    picked(store, quantity=1)
    refused("transfer_transition_forbidden", lambda: TransferStore(store).receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1",), at=NOW + timedelta(hours=6)))
    TransferStore(store).dispatch_transfer("TR-1", "BOX-1", actor=ACTOR,
                                           at=NOW + timedelta(hours=2))
    refused("receipt_before_dispatch", lambda: TransferStore(store).receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1",), at=NOW + timedelta(hours=1)))


def test_receive_expired_in_transit_must_be_recorded_damaged(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1", days=5)
    dispatched(store, quantity=1)
    transfers = TransferStore(store)
    late = NOW + timedelta(days=6)
    refused("received_unit_expired", lambda: transfers.receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1",), at=late))
    result, _ = transfers.receive_transfer(
        "TR-1", actor=ACTOR, damaged=("U-1",), at=late, quarantine_location_id="QUAR-1")
    assert result.status is TransferStatus.SHORT_RECEIVED
    assert unit_state(store, "U-1") == (ComponentStatus.QUARANTINED.value, "QUAR-1")


def test_receive_into_explicit_shelf_and_capacity_guard(store: Store) -> None:
    seed_sites(store, south_capacity=1)
    stock(store, "U-1", days=10)
    stock(store, "U-2", days=11)
    stock(store, "S-1", "SOUTH", days=10)
    dispatched(store, quantity=2)
    transfers = TransferStore(store)
    refused("location_at_capacity", lambda: transfers.receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1", "U-2"), at=NOW + timedelta(hours=6)))
    fridge(store, "SOUTH-2", capacity=5)
    result, _ = transfers.receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1", "U-2"), at=NOW + timedelta(hours=6),
        into_location_id="SOUTH-2")
    assert result.status is TransferStatus.RECEIVED
    assert unit_state(store, "U-1") == (ComponentStatus.AVAILABLE.value, "SOUTH-2")
