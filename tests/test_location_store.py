"""Repository: storage locations and lifecycle guards."""

from __future__ import annotations

from conftest import ACTOR, NOW, raises_code
from inventory_helpers import add_location, fridge, place
from inventory_helpers import seed_unit_via_sql as seed
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus, StorageLocation
from veinline.placement_store import PlacementStore
from veinline.store import Store


def test_create_get_list_locations_with_filters(store: Store) -> None:
    locations = LocationStore(store)
    fridge(store, "FRIDGE-2")
    fridge(store, "FRIDGE-1")
    add_location(store, "FREEZER-1", LocationKind.FREEZER)
    created = locations.get_location("FRIDGE-1")
    assert created.kind is LocationKind.REFRIGERATOR
    assert created.band == (2.0, 6.0)
    assert [loc.location_id for loc in locations.list_locations()] == [
        "FREEZER-1",
        "FRIDGE-1",
        "FRIDGE-2",
    ]
    only_fridges = locations.list_locations(kind=LocationKind.REFRIGERATOR)
    assert [loc.location_id for loc in only_fridges] == ["FRIDGE-1", "FRIDGE-2"]
    assert [loc.location_id for loc in locations.list_locations(limit=1, offset=1)] == ["FRIDGE-1"]
    audit = store.audit_trail("storage_location", "FRIDGE-1")
    assert [row["action"] for row in audit] == ["inventory.location_add"]
    assert audit[0]["actor"] == ACTOR


def test_duplicate_location_and_missing_location(store: Store) -> None:
    repo = LocationStore(store)
    fridge(store, "FRIDGE-DUP")
    with raises_code("duplicate_location"):
        fridge(store, "FRIDGE-DUP")
    with raises_code("location_not_found"):
        repo.get_location("NOPE-1")
    spare = StorageLocation("F-9", "Spare", LocationKind.FREEZER, -40.0, -25.0, 5)
    with raises_code("blank_actor"):
        repo.create_location(spare, actor="  ")


def test_location_status_transitions_and_guards(store: Store) -> None:
    transitions = LocationStore(store)
    fridge(store, "FRIDGE-T", capacity=5)
    seed(store, "U-T1")
    place(store, "U-T1", "FRIDGE-T")
    # Maintenance may start with units inside; decommission may not.
    maintained = transitions.transition_location(
        "FRIDGE-T", LocationStatus.MAINTENANCE, actor=ACTOR
    )
    assert maintained.status is LocationStatus.MAINTENANCE
    with raises_code("location_not_empty"):
        transitions.transition_location("FRIDGE-T", LocationStatus.DECOMMISSIONED, actor=ACTOR)
    with raises_code("location_status_unchanged"):
        transitions.transition_location("FRIDGE-T", LocationStatus.MAINTENANCE, actor=ACTOR)
    back = transitions.transition_location("FRIDGE-T", LocationStatus.ACTIVE, actor=ACTOR)
    assert back.status is LocationStatus.ACTIVE
    actions = [row["action"] for row in store.audit_trail("storage_location", "FRIDGE-T")]
    assert actions == [
        "inventory.location_add",
        "inventory.location_status",
        "inventory.location_status",
    ]


def test_decommission_empty_location_is_terminal(store: Store) -> None:
    lifecycle = LocationStore(store)
    fridge(store, "FRIDGE-OLD")
    gone = lifecycle.transition_location("FRIDGE-OLD", LocationStatus.DECOMMISSIONED, actor=ACTOR)
    assert gone.status is LocationStatus.DECOMMISSIONED
    with raises_code("location_transition_forbidden"):
        lifecycle.transition_location("FRIDGE-OLD", LocationStatus.ACTIVE, actor=ACTOR)
    seed(store, "U-OLD")
    with raises_code("location_not_active"):
        PlacementStore(store).place_unit(
            "U-OLD", "FRIDGE-OLD", actor=ACTOR, at=NOW, reason="released"
        )
