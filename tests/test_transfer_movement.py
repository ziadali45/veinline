"""Transfer store: picking, dispatch, receipt reconciliation."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from test_transfer_store import audit_actions
from transfer_helpers import approved, picked, request, seed_sites, stock
from veinline.blood import BloodGroup
from veinline.components import ComponentStatus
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
