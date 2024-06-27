"""Persistence for temperature readings, excursions, and quality holds.

Excursion flagging rule (exact): an *available* unit currently in the
location is put on quality hold (status back to ``quarantined``, in
place) when an excursion in the queried window overlaps the unit's
current stay — from its latest movement into this location (or from
before records began when no such movement exists) until the flagging
instant. A unit placed after an excursion ended is not held for it,
and a unit that left and returned is judged from its return. Held
units stay physically in place pending a move to quarantine; the hold
is a status decision, not a movement, so no movement row is written.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from veinline.errors import ConflictError
from veinline.location_store import LocationStore
from veinline.locations import LocationStatus
from veinline.store import Repository, Store, require_actor
from veinline.temperature import Excursion, TemperatureReading, find_excursions, validate_celsius
from veinline.timeutil import format_datetime, stored_datetime
from veinline.validation import validate_page


class TemperatureStore(Repository):
    """Readings and excursion holds over a shared :class:`Store`."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._locations = LocationStore(store)

    def _audit_temperature(
        self, actor: str, action: str, entity_type: str, entity_id: str, detail: str
    ) -> None:
        self._store.audit(actor, action, entity_type, entity_id, detail)

    def record_reading(
        self, location_id: str, celsius: float, *, actor: str, at: datetime, notes: str = ""
    ) -> TemperatureReading:
        recorder = require_actor(actor)
        checked = validate_celsius(celsius)
        reading = TemperatureReading(
            f"TR-{uuid.uuid4().hex}", location_id, at, checked, recorder, notes.strip()
        )
        with self._store.transaction():
            location = self._locations.get_location(location_id)
            if location.status is LocationStatus.DECOMMISSIONED:
                gone_msg = f"{location_id} decommissioned; readings refused"
                raise ConflictError(gone_msg, code="location_decommissioned")
            reading_sql = (
                "INSERT INTO temperature_readings (reading_id, location_id,"
                " recorded_at, celsius, actor, notes) VALUES (?, ?, ?, ?, ?, ?)"
            )
            reading_params = (
                reading.reading_id,
                location_id,
                format_datetime(at),
                checked,
                recorder,
                reading.notes,
            )
            self._store.execute(reading_sql, reading_params)
            self._audit_temperature(
                recorder,
                "inventory.temperature_record",
                "storage_location",
                location_id,
                f"{checked} C at {format_datetime(at)}",
            )
        return reading

    def list_readings(
        self,
        location_id: str,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> tuple[TemperatureReading, ...]:
        self._locations.get_location(location_id)
        validate_page(limit, offset)
        return self._readings(location_id, since=since, until=until, limit=limit, offset=offset)

    def _readings(
        self,
        location_id: str,
        *,
        since: datetime | None,
        until: datetime | None,
        limit: int | None,
        offset: int,
    ) -> tuple[TemperatureReading, ...]:
        # Excursion detection passes limit=None: truncating the reading
        # series would silently split or hide excursions.
        since_text = format_datetime(since) if since else None
        until_text = format_datetime(until) if until else None
        reading_rows = self._store.query(
            "SELECT reading_id, location_id, recorded_at, celsius, actor, notes"
            " FROM temperature_readings WHERE location_id = ?"
            " AND (? IS NULL OR recorded_at >= ?) AND (? IS NULL OR recorded_at <= ?)"
            " ORDER BY recorded_at, reading_id LIMIT ? OFFSET ?",
            (
                location_id,
                since_text,
                since_text,
                until_text,
                until_text,
                -1 if limit is None else limit,
                offset,
            ),
        )
        return tuple(
            TemperatureReading(
                reading_id=str(r["reading_id"]),
                location_id=str(r["location_id"]),
                recorded_at=stored_datetime(str(r["recorded_at"])),
                celsius=float(r["celsius"]),
                actor=str(r["actor"]),
                notes=str(r["notes"]),
            )
            for r in reading_rows
        )

    def excursions(
        self, location_id: str, *, since: datetime | None = None, until: datetime | None = None
    ) -> tuple[Excursion, ...]:
        """Excursions against the location's own declared band."""
        location = self._locations.get_location(location_id)
        readings = self._readings(location_id, since=since, until=until, limit=None, offset=0)
        return find_excursions(readings, band=location.band)

    def flag_excursion_units(
        self, location_id: str, *, actor: str, at: datetime, since: datetime | None = None
    ) -> tuple[str, ...]:
        """Hold available units whose current stay overlaps an excursion."""
        flagger = require_actor(actor)
        held: list[str] = []
        with self._store.transaction():
            found = self.excursions(location_id, since=since, until=at)
            if not found:
                return ()
            candidate_rows = self._store.query(
                "SELECT u.unit_id,"
                " (SELECT MAX(m.moved_at) FROM component_movements m"
                "  WHERE m.unit_id = u.unit_id AND m.to_location_id = u.location_id)"
                " AS placed_at FROM component_units u"
                " WHERE u.location_id = ? AND u.status = 'available'"
                " ORDER BY u.expires_at, u.unit_id",
                (location_id,),
            )
            for row in candidate_rows:
                placed_at = (
                    stored_datetime(str(row["placed_at"])) if row["placed_at"] is not None else None
                )
                overlapping = [e for e in found if e.overlaps(placed_at, at)]
                if not overlapping:
                    continue
                unit_id = str(row["unit_id"])
                worst = max(e.max_deviation_celsius for e in overlapping)
                hold_sql = "UPDATE component_units SET status = 'quarantined' WHERE unit_id = ?"
                self._store.execute(hold_sql, (unit_id,))
                hold_detail = (
                    f"held in {location_id}; worst deviation {worst} C"
                    f" across {len(overlapping)} excursion(s)"
                )
                self._audit_temperature(
                    flagger, "inventory.excursion_hold", "component_unit", unit_id, hold_detail
                )
                held.append(unit_id)
        return tuple(held)
