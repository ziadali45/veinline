"""Seeding helpers for inventory tests.

Donations/components/testing creators live in other areas and are not
in this worktree, so prerequisite donation and component-unit rows are
seeded here through one clearly named bound-parameter SQL helper. The
donor goes through the real ``Store.add_donor`` and locations through
the real inventory repository. At integration the coordinator can
rewire ``seed_unit_via_sql`` to the components creator.
"""

from __future__ import annotations

from datetime import datetime

from conftest import ACTOR, NOW, TODAY, make_donor, seed_donation_row, seed_unit_row
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, StorageLocation
from veinline.placement_store import PlacementStore
from veinline.store import Store


def seed_unit_via_sql(
    store: Store,
    unit_id: str,
    *,
    component_type: ComponentType = ComponentType.RED_CELLS,
    blood_group: BloodGroup = BloodGroup.O_NEG,
    status: ComponentStatus = ComponentStatus.AVAILABLE,
    expires_at: datetime | None = None,
    collected_at: datetime | None = None,
    volume_ml: int = 280,
    location_id: str | None = None,
) -> str:
    """Insert one donation + component unit row pair; returns unit_id."""
    if not store.exists("SELECT 1 FROM donors WHERE donor_id = ?", ("D-SEED",)):
        store.add_donor(make_donor("D-SEED"), actor=ACTOR, today=TODAY)
    with store.transaction():
        seed_donation_row(
            store,
            f"DON-{unit_id}",
            donor_id="D-SEED",
            blood_group=blood_group.value,
            collected_at=collected_at,
        )
        seed_unit_row(
            store,
            unit_id,
            f"DON-{unit_id}",
            component_type=component_type.value,
            blood_group=blood_group.value,
            status=status.value,
            volume_ml=volume_ml,
            collected_at=collected_at,
            expires_at=expires_at,
            location_id=location_id,
        )
    return unit_id


def add_location(
    store: Store,
    location_id: str,
    kind: LocationKind,
    *,
    band: tuple[float, float] | None = None,
    capacity: int = 10,
    name: str | None = None,
) -> StorageLocation:
    low, high = band if band is not None else kind.envelope
    return LocationStore(store).create_location(
        StorageLocation(
            location_id, name or f"{kind.value} {location_id}", kind, low, high, capacity
        ),
        actor=ACTOR,
    )


def fridge(store: Store, location_id: str = "FRIDGE-1", *, capacity: int = 10) -> StorageLocation:
    return add_location(store, location_id, LocationKind.REFRIGERATOR, capacity=capacity)


def quarantine(
    store: Store,
    location_id: str = "QUAR-1",
    *,
    band: tuple[float, float] = (2.0, 6.0),
    capacity: int = 10,
) -> StorageLocation:
    return add_location(
        store, location_id, LocationKind.QUARANTINE_STORE, band=band, capacity=capacity
    )


def place(
    store: Store, unit_id: str, location_id: str, *, at: datetime = NOW, reason: str = "released"
) -> None:
    PlacementStore(store).place_unit(unit_id, location_id, actor=ACTOR, at=at, reason=reason)
