"""Repository: excursion quality holds on available units."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW
from inventory_helpers import fridge, place
from inventory_helpers import seed_stock_unit as seed
from test_temperature_store import record_series
from veinline.components import ComponentStatus
from veinline.placement_store import PlacementStore
from veinline.store import Store
from veinline.temperature_store import TemperatureStore


def flag(store: Store, location_id: str, hours: int, actor: str = ACTOR) -> tuple[str, ...]:
    at = NOW + timedelta(hours=hours)
    return TemperatureStore(store).flag_excursion_units(location_id, actor=actor, at=at)


def test_flag_excursion_units_holds_present_available_units(store: Store) -> None:
    inventory = PlacementStore(store)
    fridge(store, "FRIDGE-FL")
    seed(store, "FL-PRESENT")
    seed(store, "FL-HELD", status=ComponentStatus.QUARANTINED)
    place(store, "FL-PRESENT", "FRIDGE-FL")
    with store.transaction():
        held_sql = "UPDATE component_units SET location_id = 'FRIDGE-FL' WHERE unit_id = 'FL-HELD'"
        store.execute(held_sql)
    record_series(store, "FRIDGE-FL", [4.0, 8.0, 8.5, 4.0], start_offset_min=30)
    held = flag(store, "FRIDGE-FL", 4, actor="quality-1")
    assert held == ("FL-PRESENT",)
    unit = inventory.get_unit("FL-PRESENT")
    assert unit.status is ComponentStatus.QUARANTINED
    assert unit.location_id == "FRIDGE-FL"  # held in place, not moved
    audit = store.audit_trail("component_unit", "FL-PRESENT")
    assert [row["action"] for row in audit] == ["inventory.place", "inventory.excursion_hold"]
    assert "worst deviation 2.5" in audit[1]["detail"]
    # Already held: a second flag run holds nothing new.
    assert flag(store, "FRIDGE-FL", 5, actor="quality-1") == ()


def test_unit_placed_after_excursion_is_not_held(store: Store) -> None:
    inventory = PlacementStore(store)
    fridge(store, "FRIDGE-LATE")
    record_series(store, "FRIDGE-LATE", [8.0, 8.0, 4.0])  # excursion NOW..NOW+30m
    seed(store, "LATE-1")
    place(store, "LATE-1", "FRIDGE-LATE", at=NOW + timedelta(hours=2))
    assert flag(store, "FRIDGE-LATE", 3) == ()
    assert inventory.get_unit("LATE-1").status is ComponentStatus.AVAILABLE


def test_unit_returned_after_excursion_judged_from_return(store: Store) -> None:
    returns = PlacementStore(store)
    fridge(store, "FRIDGE-R1")
    fridge(store, "FRIDGE-R2")
    seed(store, "RET-1")
    place(store, "RET-1", "FRIDGE-R1")
    returns.move_unit("RET-1", "FRIDGE-R2", actor=ACTOR, at=NOW + timedelta(minutes=10),
                      reason="defrost")
    record_series(store, "FRIDGE-R1", [9.0, 9.0, 4.0], start_offset_min=30)
    returns.move_unit("RET-1", "FRIDGE-R1", actor=ACTOR, at=NOW + timedelta(hours=3),
                      reason="returned")
    assert flag(store, "FRIDGE-R1", 4) == ()


def test_flag_without_excursion_holds_nothing(store: Store) -> None:
    fridge(store, "FRIDGE-CALM")
    seed(store, "CALM-1")
    place(store, "CALM-1", "FRIDGE-CALM")
    record_series(store, "FRIDGE-CALM", [3.0, 4.0, 5.0])
    assert flag(store, "FRIDGE-CALM", 2) == ()
