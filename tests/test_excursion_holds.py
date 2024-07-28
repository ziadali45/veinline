"""Repository: excursion quality holds on available units."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW
from inventory_helpers import fridge, place
from inventory_helpers import seed_unit_via_sql as seed
from test_temperature_store import record_series
from veinline.components import ComponentStatus
from veinline.placement_store import PlacementStore
from veinline.store import Store
from veinline.temperature_store import TemperatureStore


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
    flagger = TemperatureStore(store)
    held = flagger.flag_excursion_units("FRIDGE-FL", actor="quality-1", at=NOW + timedelta(hours=4))
    assert held == ("FL-PRESENT",)
    unit = inventory.get_unit("FL-PRESENT")
    assert unit.status is ComponentStatus.QUARANTINED
    assert unit.location_id == "FRIDGE-FL"  # held in place, not moved
    audit = store.audit_trail("component_unit", "FL-PRESENT")
    assert [row["action"] for row in audit] == ["inventory.place", "inventory.excursion_hold"]
    assert "worst deviation 2.5" in audit[1]["detail"]
    # Already held: a second flag run holds nothing new.
    again = flagger.flag_excursion_units(
        "FRIDGE-FL", actor="quality-1", at=NOW + timedelta(hours=5)
    )
    assert again == ()


def test_unit_placed_after_excursion_is_not_held(store: Store) -> None:
    inventory = PlacementStore(store)
    fridge(store, "FRIDGE-LATE")
    record_series(store, "FRIDGE-LATE", [8.0, 8.0, 4.0])  # excursion NOW..NOW+30m
    seed(store, "LATE-1")
    place(store, "LATE-1", "FRIDGE-LATE", at=NOW + timedelta(hours=2))
    late_flag = TemperatureStore(store).flag_excursion_units(
        "FRIDGE-LATE", actor=ACTOR, at=NOW + timedelta(hours=3)
    )
    assert late_flag == ()
    assert inventory.get_unit("LATE-1").status is ComponentStatus.AVAILABLE


def test_unit_returned_after_excursion_judged_from_return(store: Store) -> None:
    returns = PlacementStore(store)
    fridge(store, "FRIDGE-R1")
    fridge(store, "FRIDGE-R2")
    seed(store, "RET-1")
    place(store, "RET-1", "FRIDGE-R1")
    returns.move_unit(
        "RET-1", "FRIDGE-R2", actor=ACTOR, at=NOW + timedelta(minutes=10), reason="defrost"
    )
    record_series(store, "FRIDGE-R1", [9.0, 9.0, 4.0], start_offset_min=30)
    returns.move_unit(
        "RET-1", "FRIDGE-R1", actor=ACTOR, at=NOW + timedelta(hours=3), reason="returned"
    )
    return_flag = TemperatureStore(store).flag_excursion_units(
        "FRIDGE-R1", actor=ACTOR, at=NOW + timedelta(hours=4)
    )
    assert return_flag == ()


def test_flag_without_excursion_holds_nothing(store: Store) -> None:
    fridge(store, "FRIDGE-CALM")
    seed(store, "CALM-1")
    place(store, "CALM-1", "FRIDGE-CALM")
    record_series(store, "FRIDGE-CALM", [3.0, 4.0, 5.0])
    calm_flag = TemperatureStore(store).flag_excursion_units(
        "FRIDGE-CALM", actor=ACTOR, at=NOW + timedelta(hours=2)
    )
    assert calm_flag == ()
