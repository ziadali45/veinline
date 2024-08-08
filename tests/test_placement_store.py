"""Repository: placement, capacity, movement history, occupancy."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from inventory_helpers import add_location, fridge, place, quarantine
from inventory_helpers import seed_stock_unit as seed
from veinline.blood import ComponentType
from veinline.components import ComponentStatus
from veinline.location_store import LocationStore
from veinline.locations import LocationKind
from veinline.placement_store import PlacementStore
from veinline.store import Store


def test_place_move_and_history_chain(store: Store) -> None:
    movements = PlacementStore(store)
    fridge(store, "FRIDGE-A")
    fridge(store, "FRIDGE-B")
    seed(store, "U-CHAIN")
    placed = movements.place_unit("U-CHAIN", "FRIDGE-A", actor=ACTOR, at=NOW, reason="released")
    assert (placed.from_location_id, placed.to_location_id) == (None, "FRIDGE-A")
    assert movements.get_unit("U-CHAIN").location_id == "FRIDGE-A"
    later = NOW + timedelta(hours=3)
    moved = movements.move_unit(
        "U-CHAIN", "FRIDGE-B", actor="tech-2", at=later, reason="fridge defrost"
    )
    assert moved.from_location_id == "FRIDGE-A"
    history = movements.unit_location_history("U-CHAIN")
    assert [(m.from_location_id, m.to_location_id, m.reason) for m in history] == [
        (None, "FRIDGE-A", "released"),
        ("FRIDGE-A", "FRIDGE-B", "fridge defrost"),
    ]
    assert (history[1].actor, history[1].moved_at) == ("tech-2", later)
    audit = store.audit_trail("component_unit", "U-CHAIN")
    assert [row["action"] for row in audit] == ["inventory.place", "inventory.move"]


def test_place_move_state_refusals(store: Store) -> None:
    placement = PlacementStore(store)
    fridge(store, "FRIDGE-P1")
    fridge(store, "FRIDGE-P2")
    seed(store, "U-P1")
    refused(
        "unit_not_placed",
        lambda: placement.move_unit("U-P1", "FRIDGE-P1", actor=ACTOR, at=NOW, reason="early"),
    )
    place(store, "U-P1", "FRIDGE-P1")
    refused(
        "unit_already_placed",
        lambda: placement.place_unit("U-P1", "FRIDGE-P2", actor=ACTOR, at=NOW, reason="again"),
    )
    refused(
        "unit_already_there",
        lambda: placement.move_unit("U-P1", "FRIDGE-P1", actor=ACTOR, at=NOW, reason="same"),
    )
    refused(
        "unit_not_found",
        lambda: placement.place_unit("U-404", "FRIDGE-P1", actor=ACTOR, at=NOW, reason="ghost"),
    )
    refused(
        "blank_movement_reason",
        lambda: placement.move_unit("U-P1", "FRIDGE-P2", actor=ACTOR, at=NOW, reason="   "),
    )
    # Refusals wrote nothing: still one movement, still in FRIDGE-P1.
    assert len(placement.unit_location_history("U-P1")) == 1
    assert placement.get_unit("U-P1").location_id == "FRIDGE-P1"


def test_capacity_enforced_and_freed_by_move_out(store: Store) -> None:
    shelves = PlacementStore(store)
    fridge(store, "FRIDGE-C1", capacity=2)
    fridge(store, "FRIDGE-C2", capacity=2)
    for unit_id in ("U-C1", "U-C2", "U-C3"):
        seed(store, unit_id)
    place(store, "U-C1", "FRIDGE-C1")
    place(store, "U-C2", "FRIDGE-C1")
    refused("location_at_capacity", lambda: place(store, "U-C3", "FRIDGE-C1"))
    shelves.move_unit("U-C1", "FRIDGE-C2", actor=ACTOR, at=NOW, reason="rebalance")
    place(store, "U-C3", "FRIDGE-C1")
    assert LocationStore(store).stored_unit_count("FRIDGE-C1") == 2


def test_placement_rules_enforced_by_repository(store: Store) -> None:
    rules = PlacementStore(store)
    fridge(store, "FRIDGE-R")
    quarantine(store, "QUAR-R")
    add_location(store, "INC-R", LocationKind.PLATELET_INCUBATOR)
    seed(store, "U-QUAR", status=ComponentStatus.QUARANTINED)
    refused(
        "quarantined_requires_quarantine_store",
        lambda: rules.place_unit("U-QUAR", "FRIDGE-R", actor=ACTOR, at=NOW, reason="early"),
    )
    place(store, "U-QUAR", "QUAR-R", reason="awaiting tests")
    seed(store, "U-PLT", component_type=ComponentType.PLATELETS)
    refused(
        "platelets_require_incubator",
        lambda: rules.place_unit("U-PLT", "FRIDGE-R", actor=ACTOR, at=NOW, reason="wrong shelf"),
    )
    place(store, "U-PLT", "INC-R", reason="agitating")
    seed(store, "U-POOL", status=ComponentStatus.POOLED)
    refused(
        "unit_not_movable",
        lambda: rules.place_unit("U-POOL", "FRIDGE-R", actor=ACTOR, at=NOW, reason="consumed"),
    )


def test_discarded_unit_moves_to_quarantine_for_disposal(store: Store) -> None:
    disposal = PlacementStore(store)
    fridge(store, "FRIDGE-D1")
    fridge(store, "FRIDGE-D2")
    quarantine(store, "QUAR-D", band=(-40.0, -25.0))
    seed(store, "U-DISC", location_id="FRIDGE-D1")
    # Simulate the components area discarding a placed unit.
    with store.transaction():
        discard_sql = "UPDATE component_units SET status = 'discarded' WHERE unit_id = ?"
        store.execute(discard_sql, ("U-DISC",))
    refused(
        "disposal_requires_quarantine",
        lambda: disposal.move_unit("U-DISC", "FRIDGE-D2", actor=ACTOR, at=NOW, reason="shuffle"),
    )
    # Band containment is waived for disposal segregation.
    disposal.move_unit("U-DISC", "QUAR-D", actor=ACTOR, at=NOW, reason="disposal hold")
    assert disposal.get_unit("U-DISC").location_id == "QUAR-D"


def test_occupancy_and_units_in_location_fefo(store: Store) -> None:
    occupancy = PlacementStore(store)
    fridge(store, "FRIDGE-O", capacity=10)
    seed(store, "U-LATE", expires_at=NOW + timedelta(days=9))
    seed(store, "U-EARLY", expires_at=NOW + timedelta(days=2))
    seed(store, "U-HELD-O", status=ComponentStatus.QUARANTINED, expires_at=NOW + timedelta(days=1))
    seed(store, "U-POOL-O", status=ComponentStatus.POOLED)
    place(store, "U-LATE", "FRIDGE-O")
    place(store, "U-EARLY", "FRIDGE-O")
    # Held/pooled rows placed directly to test counting, bypassing rules
    # the way a quality hold (status change in place) would leave them.
    with store.transaction():
        shelf_sql = (
            "UPDATE component_units SET location_id = 'FRIDGE-O'"
            " WHERE unit_id IN ('U-HELD-O', 'U-POOL-O')"
        )
        store.execute(shelf_sql)
    counts = LocationStore(store).occupancy("FRIDGE-O")
    assert counts[ComponentStatus.AVAILABLE] == 2
    assert counts[ComponentStatus.QUARANTINED] == 1
    assert counts[ComponentStatus.EXPIRED] == 0
    assert ComponentStatus.POOLED not in counts
    units = occupancy.units_in_location("FRIDGE-O")
    assert [unit.unit_id for unit in units] == ["U-HELD-O", "U-EARLY", "U-LATE"]
    page = occupancy.units_in_location("FRIDGE-O", limit=1, offset=2)
    assert [unit.unit_id for unit in page] == ["U-LATE"]
    refused("bad_page", lambda: occupancy.units_in_location("FRIDGE-O", limit=0))
    refused("location_not_found", lambda: occupancy.units_in_location("NOPE-O"))
