"""Persistence for storage locations and their lifecycle.

Occupancy and capacity counts consider only physically stored unit
statuses; pooled/split units keep their row for traceability but
occupy no shelf space.
"""

from __future__ import annotations

from veinline.components import ComponentStatus
from veinline.failures import block
from veinline.inventory_rows import STORED_PLACEHOLDERS, STORED_STATUSES
from veinline.locations import (
    LocationKind,
    LocationStatus,
    StorageLocation,
    location_transition_refusal,
    validate_location,
)
from veinline.repository import Repository


class LocationStore(Repository):
    """Storage locations over a shared :class:`Store`."""

    def create_location(self, location: StorageLocation, *, actor: str) -> StorageLocation:
        checked = validate_location(location)
        with self._write(actor) as creator:
            self._require_new("storage_locations", checked.location_id, "duplicate_location")
            # A new location always starts active, whatever the caller set.
            self._insert("storage_locations", checked, status=LocationStatus.ACTIVE.value)
            add_detail = (f"{checked.kind.value} {checked.temp_min_celsius}.."
                          f"{checked.temp_max_celsius} capacity {checked.capacity_units}")
            self._audit(creator, "inventory.location_add", "storage_location",
                        checked.location_id, add_detail)
        return self.get_location(checked.location_id)

    def get_location(self, location_id: str) -> StorageLocation:
        return self._get("storage_locations", location_id, "location_not_found", StorageLocation)

    def list_locations(
        self,
        *,
        kind: LocationKind | None = None,
        status: LocationStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[StorageLocation, ...]:
        return self._page(
            "storage_locations", {"kind": kind, "status": status}, "location_id",
            StorageLocation, limit=limit, offset=offset,
        )

    def occupancy(self, location_id: str) -> dict[ComponentStatus, int]:
        """Physically stored unit counts by status; zero-filled."""
        self.get_location(location_id)
        occupancy_rows = self._query(
            "SELECT status, COUNT(*) AS units FROM component_units"
            " WHERE location_id = ? GROUP BY status", (location_id,))
        stored_counts = {ComponentStatus.parse(str(occupancy_row["status"])):
                         int(occupancy_row["units"]) for occupancy_row in occupancy_rows}
        return {stored_status: stored_counts.get(stored_status, 0)
                for stored_status in ComponentStatus if stored_status.physically_stored}

    def stored_unit_count(self, location_id: str) -> int:
        return self._count(
            "SELECT COUNT(*) FROM component_units WHERE location_id = ?"
            f" AND status IN ({STORED_PLACEHOLDERS})", (location_id, *STORED_STATUSES))

    def transition_location(
        self, location_id: str, target: LocationStatus, *, actor: str
    ) -> StorageLocation:
        with self._write(actor) as changer:
            current = self.get_location(location_id)
            refusal = location_transition_refusal(current.status, target)
            if refusal is not None:
                block(f"{location_id}: {current.status.value} -> {target.value}", refusal)
            if target is LocationStatus.DECOMMISSIONED:
                inside = self.stored_unit_count(location_id)
                if inside > 0:
                    block(f"{location_id} holds {inside} unit(s); empty it first",
                          "location_not_empty")
            self._update("storage_locations", location_id, {"status": target.value})
            self._audit(changer, "inventory.location_status", "storage_location",
                        location_id, f"{current.status.value} -> {target.value}")
        return self.get_location(location_id)
