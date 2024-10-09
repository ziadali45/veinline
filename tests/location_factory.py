"""Factory for storage-location domain objects in tests."""

from __future__ import annotations

from veinline.locations import LocationKind, StorageLocation


def make_location(kind: LocationKind, band: tuple[float, float], *,
                  capacity: int = 10) -> StorageLocation:
    return StorageLocation(location_id="LOC-1", name="Test location", kind=kind,
                           temp_min_celsius=band[0], temp_max_celsius=band[1],
                           capacity_units=capacity)
