"""Transfer store: picking, dispatch, receipt reconciliation."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from inventory_helpers import add_location, fridge
from test_transfer_store import audit_actions
from transfer_helpers import (
    approved,
    dispatched,
    picked,
    receive,
    request,
    seed_sites,
    set_location_status,
    stock,
)
from veinline.blood import BloodGroup
from veinline.components import ComponentStatus
from veinline.locations import LocationKind, LocationStatus
from veinline.placement_store import PlacementStore
from veinline.store import Store
from veinline.transfer_store import TransferStore
from veinline.transfers import TransferStatus, TransferUnitOutcome

pytest_plugins = ["transfer_helpers"]

ARRIVES = NOW + timedelta(hours=24)


def unit_state(store: Store, unit_id: str) -> tuple[str, str | None]:
    row = store.query_one(
        "SELECT status, location_id FROM component_units WHERE unit_id = ?", (unit_id,))
    assert row is not None, unit_id
    return str(row["status"]), row["location_id"] and str(row["location_id"])


def test_pick_reserves_fefo_units_at_source(seeded: Store) -> None:
    stock(seeded, "U-LATE", days=20)
    stock(seeded, "U-EARLY", days=8)
    stock(seeded, "U-MID", days=12)
    stock(seeded, "U-OTHER-GROUP", days=6, group=BloodGroup.A_POS)
    stock(seeded, "U-AT-SOUTH", "SOUTH", days=6)
    result = picked(seeded, quantity=2)
    assert result.status is TransferStatus.PICKED and result.picked_at == NOW
    units = TransferStore(seeded).transfer_units("TR-1")
    assert [unit.unit_id for unit in units] == ["U-EARLY", "U-MID"]
    assert all(unit.outcome is TransferUnitOutcome.PICKED for unit in units)
    assert unit_state(seeded, "U-EARLY") == (ComponentStatus.RESERVED.value, "NORTH")
    assert unit_state(seeded, "U-LATE") == (ComponentStatus.AVAILABLE.value, "NORTH")
    assert audit_actions(seeded) == ["transfer.request", "transfer.approve", "transfer.pick"]


def test_pick_skips_units_too_short_dated_on_arrival(seeded: Store) -> None:
    stock(seeded, "U-SHORT", days=3)  # 72h left at pick, 48h on arrival
    stock(seeded, "U-LONG", days=10)
    picked(seeded, quantity=1)
    assert [unit.unit_id for unit in TransferStore(seeded).transfer_units("TR-1")] == ["U-LONG"]
    assert unit_state(seeded, "U-SHORT")[0] == ComponentStatus.AVAILABLE.value


def test_pick_with_lower_shelf_minimum_takes_short_dated_unit(seeded: Store) -> None:
    stock(seeded, "U-SHORT", days=3)
    approved(seeded, quantity=1)
    TransferStore(seeded).pick_transfer("TR-1", actor=ACTOR, at=NOW, arrival_at=ARRIVES,
                                       min_shelf_hours=24)
    assert [unit.unit_id for unit in TransferStore(seeded).transfer_units("TR-1")] == ["U-SHORT"]


def test_pick_refuses_partial_and_leaves_stock_untouched(seeded: Store) -> None:
    stock(seeded, "U-1", days=9)
    approved(seeded, quantity=2)
    refused("insufficient_transfer_stock", lambda: TransferStore(seeded).pick_transfer(
        "TR-1", actor=ACTOR, at=NOW, arrival_at=ARRIVES))
    assert unit_state(seeded, "U-1")[0] == ComponentStatus.AVAILABLE.value
    assert TransferStore(seeded).get_transfer("TR-1").status is TransferStatus.APPROVED
    assert TransferStore(seeded).transfer_units("TR-1") == ()


def test_pick_requires_approved_and_sane_arrival(seeded: Store) -> None:
    stock(seeded, "U-1", days=10)
    request(seeded, quantity=1)
    refused("transfer_transition_forbidden", lambda: TransferStore(seeded).pick_transfer(
        "TR-1", actor=ACTOR, at=NOW, arrival_at=ARRIVES))
    refused("arrival_before_pick", lambda: TransferStore(seeded).pick_transfer(
        "TR-1", actor=ACTOR, at=NOW, arrival_at=NOW - timedelta(hours=1)))


def test_cancel_after_pick_releases_units_to_source_shelf(stocked: Store) -> None:
    picked(stocked, quantity=2)
    cancelled = TransferStore(stocked).cancel_transfer(
        "TR-1", actor=ACTOR, reason="courier cancelled", at=NOW + timedelta(hours=1))
    assert cancelled.status is TransferStatus.CANCELLED
    assert unit_state(stocked, "U-1") == (ComponentStatus.AVAILABLE.value, "NORTH")
    assert unit_state(stocked, "U-2") == (ComponentStatus.AVAILABLE.value, "NORTH")
    outcomes = [unit.outcome for unit in TransferStore(stocked).transfer_units("TR-1")]
    assert outcomes == [TransferUnitOutcome.RELEASED, TransferUnitOutcome.RELEASED]


def test_dispatch_moves_reserved_units_into_box_with_movements(stocked: Store) -> None:
    result = dispatched(stocked, quantity=2)
    assert result.status is TransferStatus.IN_TRANSIT
    assert result.box_location_id == "BOX-1"
    assert result.dispatched_at == NOW + timedelta(hours=1)
    assert unit_state(stocked, "U-1") == (ComponentStatus.RESERVED.value, "BOX-1")
    history = PlacementStore(stocked).unit_location_history("U-1")
    assert [(move.from_location_id, move.to_location_id, move.reason) for move in history] == [
        (None, "NORTH", "released"), ("NORTH", "BOX-1", "transfer TR-1 dispatch")]
    assert audit_actions(stocked)[-1] == "transfer.dispatch"
    refused("transfer_transition_forbidden", lambda: TransferStore(stocked).cancel_transfer(
        "TR-1", actor=ACTOR, reason="too late", at=NOW + timedelta(hours=2)))


def test_dispatch_refuses_wrong_box_kind_band_and_capacity(stocked: Store) -> None:
    add_location(stocked, "BOX-SMALL", LocationKind.TRANSPORT_BOX, band=(2.0, 6.0), capacity=1)
    add_location(stocked, "BOX-WARM", LocationKind.TRANSPORT_BOX, band=(20.0, 24.0), capacity=10)
    picked(stocked)
    refused("not_a_transport_box", lambda: TransferStore(stocked).dispatch_transfer(
        "TR-1", "SOUTH", actor=ACTOR, at=NOW))
    refused("band_not_contained", lambda: TransferStore(stocked).dispatch_transfer(
        "TR-1", "BOX-WARM", actor=ACTOR, at=NOW))
    refused("location_at_capacity", lambda: TransferStore(stocked).dispatch_transfer(
        "TR-1", "BOX-SMALL", actor=ACTOR, at=NOW))
    refused("location_not_found", lambda: TransferStore(stocked).dispatch_transfer(
        "TR-1", "BOX-404", actor=ACTOR, at=NOW))
    assert unit_state(stocked, "U-1") == (ComponentStatus.RESERVED.value, "NORTH")


def test_dispatch_requires_picked_status(stocked: Store) -> None:
    approved(stocked, quantity=1)
    refused("transfer_transition_forbidden", lambda: TransferStore(stocked).dispatch_transfer(
        "TR-1", "BOX-1", actor=ACTOR, at=NOW))


def test_receive_intact_units_become_destination_stock(stocked: Store) -> None:
    dispatched(stocked)
    result, outcome = receive(stocked, received=("U-2", "U-1"))
    assert result.status is TransferStatus.RECEIVED
    assert result.received_at == NOW + timedelta(hours=6)
    assert outcome.is_complete and outcome.received == ("U-1", "U-2")
    assert unit_state(stocked, "U-1") == (ComponentStatus.AVAILABLE.value, "SOUTH")
    units = TransferStore(stocked).transfer_units("TR-1")
    assert [unit.outcome for unit in units] == [TransferUnitOutcome.RECEIVED] * 2
    assert all(unit.received_at == NOW + timedelta(hours=6) for unit in units)
    history = PlacementStore(stocked).unit_location_history("U-2")
    assert (history[-1].from_location_id, history[-1].to_location_id) == ("BOX-1", "SOUTH")
    assert audit_actions(stocked)[-1] == "transfer.receive"


def test_receive_damaged_to_quarantine_and_short_unplaced(stocked: Store) -> None:
    dispatched(stocked, quantity=3)
    result, outcome = receive(stocked, received=("U-1",), damaged=("U-2",), short=("U-3",),
        at=NOW + timedelta(hours=6), quarantine_location_id="QUAR-1")
    assert result.status is TransferStatus.SHORT_RECEIVED
    assert (outcome.received, outcome.damaged, outcome.short) == (("U-1",), ("U-2",), ("U-3",))
    assert unit_state(stocked, "U-1") == (ComponentStatus.AVAILABLE.value, "SOUTH")
    assert unit_state(stocked, "U-2") == (ComponentStatus.QUARANTINED.value, "QUAR-1")
    assert unit_state(stocked, "U-3") == (ComponentStatus.QUARANTINED.value, None)
    outcomes = {unit.unit_id: unit.outcome
                for unit in TransferStore(stocked).transfer_units("TR-1")}
    assert outcomes == {"U-1": TransferUnitOutcome.RECEIVED,
                        "U-2": TransferUnitOutcome.DAMAGED,
                        "U-3": TransferUnitOutcome.SHORT}


def test_receive_refuses_incomplete_or_foreign_accounting(stocked: Store) -> None:
    dispatched(stocked)
    refused("receipt_incomplete", lambda: receive(stocked, received=("U-1",)))
    refused("unit_not_on_transfer", lambda: receive(stocked, received=("U-1", "U-9")))
    assert unit_state(stocked, "U-1") == (ComponentStatus.RESERVED.value, "BOX-1")
    assert TransferStore(stocked).get_transfer("TR-1").status is TransferStatus.IN_TRANSIT


def test_receive_damaged_requires_quarantine_store(stocked: Store) -> None:
    dispatched(stocked, quantity=1)
    refused("quarantine_location_required", lambda: receive(stocked, damaged=("U-1",)))
    refused("not_a_quarantine_store", lambda: receive(stocked, damaged=("U-1",),
        quarantine_location_id="SOUTH"))


def test_receive_refuses_before_dispatch_and_wrong_status(stocked: Store) -> None:
    picked(stocked, quantity=1)
    refused("transfer_transition_forbidden", lambda: receive(stocked, received=("U-1",)))
    TransferStore(stocked).dispatch_transfer("TR-1", "BOX-1", actor=ACTOR,
                                           at=NOW + timedelta(hours=2))
    refused("receipt_before_dispatch",
            lambda: receive(stocked, received=("U-1",), at=NOW + timedelta(hours=1)))


def test_receive_expired_in_transit_must_be_recorded_damaged(seeded: Store) -> None:
    stock(seeded, "U-1", days=5)
    dispatched(seeded, quantity=1)
    late = NOW + timedelta(days=6)
    refused("received_unit_expired", lambda: TransferStore(seeded).receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1",), at=late))
    result, _ = TransferStore(seeded).receive_transfer(
        "TR-1", actor=ACTOR, damaged=("U-1",), at=late, quarantine_location_id="QUAR-1")
    assert result.status is TransferStatus.SHORT_RECEIVED
    assert unit_state(seeded, "U-1") == (ComponentStatus.QUARANTINED.value, "QUAR-1")


def test_receive_into_explicit_shelf_and_capacity_guard(store: Store) -> None:
    seed_sites(store, south_capacity=1)
    stock(store, "U-1", days=10)
    stock(store, "U-2", days=11)
    stock(store, "S-1", "SOUTH", days=10)
    dispatched(store, quantity=2)
    refused("location_at_capacity", lambda: TransferStore(store).receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1", "U-2")))
    fridge(store, "SOUTH-2", capacity=5)
    result, _ = TransferStore(store).receive_transfer(
        "TR-1", actor=ACTOR, received=("U-1", "U-2"),
        into_location_id="SOUTH-2")
    assert result.status is TransferStatus.RECEIVED
    assert unit_state(store, "U-1") == (ComponentStatus.AVAILABLE.value, "SOUTH-2")


def test_dispatch_refuses_inactive_box_and_changed_unit_state(stocked: Store) -> None:
    picked(stocked, quantity=1)
    set_location_status(stocked, "BOX-1", LocationStatus.MAINTENANCE)
    refused("box_not_active", lambda: TransferStore(stocked).dispatch_transfer(
        "TR-1", "BOX-1", actor=ACTOR, at=NOW))
    set_location_status(stocked, "BOX-1", LocationStatus.ACTIVE)
    # A unit whose status changed under the transfer fails the guard
    # instead of moving on stale state.
    stocked.execute("UPDATE component_units SET status = 'available' WHERE unit_id = 'U-1'")
    refused("unit_state_changed", lambda: TransferStore(stocked).dispatch_transfer(
        "TR-1", "BOX-1", actor=ACTOR, at=NOW))


def test_receive_damaged_refuses_inactive_quarantine(stocked: Store) -> None:
    dispatched(stocked, quantity=1)
    set_location_status(stocked, "QUAR-1", LocationStatus.MAINTENANCE)
    refused("location_not_active", lambda: receive(
        stocked, damaged=("U-1",), quarantine_location_id="QUAR-1"))
