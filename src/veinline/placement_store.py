"""Unit placement and movement history.

This repository owns ``component_units.location_id``. Other areas
create units unplaced (location NULL); every later change of location
goes through here so capacity, placement rules, the movement row, and
the audit row commit together.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from veinline.failures import block
from veinline.inventory_rows import (
    STORED_PLACEHOLDERS,
    STORED_STATUSES,
    UNIT_COLUMNS,
    Movement,
)
from veinline.location_store import LocationStore
from veinline.locations import LocationStatus
from veinline.placement import StockUnit, require_placement
from veinline.records import from_row
from veinline.repository import Repository, page
from veinline.store import Store
from veinline.timeutil import format_datetime
from veinline.validation import require_text

_INSERT_MOVEMENT = (
    "INSERT INTO component_movements (movement_id, unit_id, from_location_id,"
    " to_location_id, moved_at, actor, reason) VALUES (?, ?, ?, ?, ?, ?, ?)"
)


class PlacementStore(Repository):
    """Placement and movements over a shared :class:`Store`."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._locations = LocationStore(store)

    def get_unit(self, unit_id: str) -> StockUnit:
        return self._get("component_units", unit_id, "unit_not_found", StockUnit)

    def place_unit(
        self, unit_id: str, location_id: str, *, actor: str, at: datetime, reason: str
    ) -> Movement:
        """Place a previously unplaced unit; refuses if already placed."""
        return self._relocate(unit_id, location_id, actor=actor, at=at, reason=reason, initial=True)

    def move_unit(
        self, unit_id: str, location_id: str, *, actor: str, at: datetime, reason: str
    ) -> Movement:
        """Move a placed unit; refuses when unplaced or already there."""
        return self._relocate(unit_id, location_id, actor=actor, at=at, reason=reason,
                              initial=False)

    def _relocate(self, unit_id: str, location_id: str, *, actor: str, at: datetime,
                  reason: str, initial: bool) -> Movement:
        why = require_text(reason, "movement_reason")
        with self._write(actor) as mover:
            # Re-read both rows inside the transaction: the placement
            # decision and capacity count must see committed state,
            # not whatever the caller read earlier.
            unit = self.get_unit(unit_id)
            destination = self._locations.get_location(location_id)
            if initial and unit.location_id is not None:
                block(f"{unit_id} already placed in {unit.location_id}; use move",
                      "unit_already_placed")
            if not initial and unit.location_id is None:
                block(f"{unit_id} is unplaced; use place", "unit_not_placed")
            if unit.location_id == location_id:
                block(f"{unit_id} already in {location_id}", "unit_already_there")
            if destination.status is not LocationStatus.ACTIVE:
                block(f"{location_id} is {destination.status.value}; no placements",
                      "location_not_active")
            require_placement(unit.status, unit.component_type, destination, unit_id=unit_id)
            if self._locations.stored_unit_count(location_id) >= destination.capacity_units:
                block(f"{location_id} at capacity {destination.capacity_units}",
                      "location_at_capacity")
            movement = Movement(movement_id=f"MV-{uuid.uuid4().hex}", unit_id=unit_id,
                                from_location_id=unit.location_id, to_location_id=location_id,
                                moved_at=at, actor=mover, reason=why)
            self._update("component_units", unit_id, {"location_id": location_id})
            self._execute(_INSERT_MOVEMENT, (movement.movement_id, unit_id, unit.location_id,
                                             location_id, format_datetime(at), mover, why))
            move_action = "inventory.place" if initial else "inventory.move"
            self._audit(mover, move_action, "component_unit", unit_id,
                        f"{unit.location_id or 'unplaced'} -> {location_id}: {why}")
        return movement

    def unit_location_history(self, unit_id: str) -> tuple[Movement, ...]:
        self.get_unit(unit_id)
        movement_rows = self._query(
            "SELECT movement_id, unit_id, from_location_id, to_location_id, moved_at,"
            " actor, reason FROM component_movements WHERE unit_id = ?"
            " ORDER BY moved_at, movement_id", (unit_id,))
        return tuple(from_row(Movement, movement_row) for movement_row in movement_rows)

    def units_in_location(
        self, location_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[StockUnit, ...]:
        """Units physically in a location, FEFO order, paged."""
        self._locations.get_location(location_id)
        # The status IN (...) filter does not fit _page's equality filters.
        shelf_rows = page(self._store, "component_units",
                          [("location_id = ?", location_id),
                           (f"status IN ({STORED_PLACEHOLDERS})", STORED_STATUSES)],
                          "expires_at, unit_id", (limit, offset), columns=UNIT_COLUMNS)
        return tuple(from_row(StockUnit, shelf_row) for shelf_row in shelf_rows)
