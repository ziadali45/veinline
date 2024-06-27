"""Unit placement and movement history.

This repository owns ``component_units.location_id``. Other areas
create units unplaced (location NULL); every later change of location
goes through here so capacity, placement rules, the movement row, and
the audit row commit together.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from veinline.errors import ConflictError, NotFoundError
from veinline.inventory_rows import (
    STORED_PLACEHOLDERS,
    STORED_STATUSES,
    UNIT_COLUMNS,
    Movement,
    movement_from_row,
    unit_from_row,
)
from veinline.location_store import LocationStore
from veinline.locations import LocationStatus
from veinline.placement import StockUnit, require_placement
from veinline.store import Repository, Store, require_actor
from veinline.timeutil import format_datetime
from veinline.validation import require_text, validate_page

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
        unit_row = self._store.query_one(
            f"SELECT {UNIT_COLUMNS} FROM component_units WHERE unit_id = ?", (unit_id,)
        )
        if unit_row is None:
            raise NotFoundError(f"unit {unit_id} not found", code="unit_not_found")
        return unit_from_row(unit_row)

    def place_unit(
        self, unit_id: str, location_id: str, *, actor: str, at: datetime, reason: str
    ) -> Movement:
        """Place a previously unplaced unit; refuses if already placed."""
        return self._relocate(unit_id, location_id, actor=actor, at=at, reason=reason, initial=True)

    def move_unit(
        self, unit_id: str, location_id: str, *, actor: str, at: datetime, reason: str
    ) -> Movement:
        """Move a placed unit; refuses when unplaced or already there."""
        return self._relocate(
            unit_id, location_id, actor=actor, at=at, reason=reason, initial=False
        )

    def _relocate(
        self,
        unit_id: str,
        location_id: str,
        *,
        actor: str,
        at: datetime,
        reason: str,
        initial: bool,
    ) -> Movement:
        mover = require_actor(actor)
        why = require_text(reason, "movement_reason")
        with self._store.transaction():
            # Re-read both rows inside the transaction: the placement
            # decision and capacity count must see committed state,
            # not whatever the caller read earlier.
            unit = self.get_unit(unit_id)
            destination = self._locations.get_location(location_id)
            if initial and unit.location_id is not None:
                placed_msg = f"{unit_id} already placed in {unit.location_id}; use move"
                raise ConflictError(placed_msg, code="unit_already_placed")
            if not initial and unit.location_id is None:
                raise ConflictError(f"{unit_id} is unplaced; use place", code="unit_not_placed")
            if unit.location_id == location_id:
                there_msg = f"{unit_id} already in {location_id}"
                raise ConflictError(there_msg, code="unit_already_there")
            if destination.status is not LocationStatus.ACTIVE:
                inactive_msg = f"{location_id} is {destination.status.value}; no placements"
                raise ConflictError(inactive_msg, code="location_not_active")
            require_placement(unit.status, unit.component_type, destination, unit_id=unit_id)
            if self._locations.stored_unit_count(location_id) >= destination.capacity_units:
                capacity_msg = f"{location_id} at capacity {destination.capacity_units}"
                raise ConflictError(capacity_msg, code="location_at_capacity")
            movement = Movement(
                movement_id=f"MV-{uuid.uuid4().hex}",
                unit_id=unit_id,
                from_location_id=unit.location_id,
                to_location_id=location_id,
                moved_at=at,
                actor=mover,
                reason=why,
            )
            place_sql = "UPDATE component_units SET location_id = ? WHERE unit_id = ?"
            self._store.execute(place_sql, (location_id, unit_id))
            movement_params = (
                movement.movement_id,
                unit_id,
                unit.location_id,
                location_id,
                format_datetime(at),
                mover,
                why,
            )
            self._store.execute(_INSERT_MOVEMENT, movement_params)
            move_action = "inventory.place" if initial else "inventory.move"
            self._store.audit(
                mover,
                move_action,
                "component_unit",
                unit_id,
                f"{unit.location_id or 'unplaced'} -> {location_id}: {why}",
            )
        return movement

    def unit_location_history(self, unit_id: str) -> tuple[Movement, ...]:
        self.get_unit(unit_id)
        movement_rows = self._store.query(
            "SELECT movement_id, unit_id, from_location_id, to_location_id, moved_at,"
            " actor, reason FROM component_movements WHERE unit_id = ?"
            " ORDER BY moved_at, movement_id",
            (unit_id,),
        )
        return tuple(movement_from_row(row) for row in movement_rows)

    def units_in_location(
        self, location_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[StockUnit, ...]:
        """Units physically in a location, FEFO order, paged."""
        self._locations.get_location(location_id)
        validate_page(limit, offset)
        shelf_rows = self._store.query(
            f"SELECT {UNIT_COLUMNS} FROM component_units WHERE location_id = ?"
            f" AND status IN ({STORED_PLACEHOLDERS}) ORDER BY expires_at, unit_id LIMIT ? OFFSET ?",
            (location_id, *STORED_STATUSES, limit, offset),
        )
        return tuple(unit_from_row(row) for row in shelf_rows)
