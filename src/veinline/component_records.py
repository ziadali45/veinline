"""Row mapping and shared writes for component units.

Both the mutation repository and the query module read units through
here, so a stored row becomes a ``ComponentUnit`` in exactly one way.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import NoReturn

from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit, DiscardReason, Units
from veinline.failures import block, missing
from veinline.repository import render_values
from veinline.store import Repository, Store, require_actor
from veinline.timeutil import format_datetime, require_aware, stored_datetime
from veinline.validation import validate_page

UNIT_COLUMNS = (
    "unit_id, donation_id, parent_unit_id, component_type, blood_group,"
    " status, volume_ml, collected_at, expires_at, created_at, location_id,"
    " discard_reason, irradiated_at, washed_at, frozen_at, thawed_at, notes"
)

MAX_UNIT_ID_LENGTH = 64


def _optional_text(row: sqlite3.Row, column: str) -> str | None:
    value = row[column]
    return None if value is None else str(value)


def unit_from_row(row: sqlite3.Row) -> ComponentUnit:
    reason = str(row["discard_reason"])
    return ComponentUnit(
        unit_id=str(row["unit_id"]),
        donation_id=_optional_text(row, "donation_id"),
        parent_unit_id=_optional_text(row, "parent_unit_id"),
        component_type=ComponentType.parse(str(row["component_type"])),
        blood_group=BloodGroup.parse(str(row["blood_group"])),
        status=ComponentStatus.parse(str(row["status"])),
        volume_ml=int(row["volume_ml"]),
        collected_at=stored_datetime(str(row["collected_at"])),
        expires_at=stored_datetime(str(row["expires_at"])),
        created_at=stored_datetime(str(row["created_at"])),
        location_id=_optional_text(row, "location_id"),
        discard_reason=DiscardReason.parse(reason) if reason else None,
        irradiated_at=_optional_moment(row, "irradiated_at"),
        washed_at=_optional_moment(row, "washed_at"),
        frozen_at=_optional_moment(row, "frozen_at"),
        thawed_at=_optional_moment(row, "thawed_at"),
        notes=str(row["notes"]),
    )


def _units_from_rows(rows: list[sqlite3.Row]) -> Units:
    return tuple(unit_from_row(row) for row in rows)


def _optional_moment(row: sqlite3.Row, column: str) -> datetime | None:
    value = row[column]
    return None if value is None else stored_datetime(str(value))


def unit_not_found(unit_id: str) -> NoReturn:
    missing(f"component unit {unit_id} not found", "unit_not_found")


def donation_not_found(donation_id: str) -> NoReturn:
    missing(f"donation {donation_id} not found", "donation_not_found")


def fetch_unit(store: Store, unit_id: str) -> ComponentUnit:
    row = store.query_one(
        f"SELECT {UNIT_COLUMNS} FROM component_units WHERE unit_id = ?", (unit_id,)
    )
    if row is None:
        unit_not_found(unit_id)
    return unit_from_row(row)


def ensure_new_unit_id(store: Store, unit_id: str) -> str:
    """Generated IDs are deterministic, so a collision means reuse."""
    if len(unit_id) > MAX_UNIT_ID_LENGTH:
        block(f"unit id {unit_id!r} over {MAX_UNIT_ID_LENGTH} characters", "unit_id_too_long")
    if store.exists("SELECT 1 FROM component_units WHERE unit_id = ?", (unit_id,)):
        block(f"component unit {unit_id} already exists", "duplicate_unit_id")
    return unit_id


def insert_unit(store: Store, unit: ComponentUnit) -> None:
    # ComponentUnit field order mirrors UNIT_COLUMNS by design.
    values = render_values(unit, storage=True)
    values["discard_reason"] = values["discard_reason"] or ""
    placeholders = ", ".join(["?"] * len(values))
    sql = f"INSERT INTO component_units ({UNIT_COLUMNS}) VALUES ({placeholders})"
    store.execute(sql, tuple(values.values()))


def set_status(store: Store, unit: ComponentUnit, target: ComponentStatus) -> ComponentUnit:
    """Persist a guarded transition; the domain object checks legality."""
    moved = unit.transition_to(target)
    sql = "UPDATE component_units SET status = ? WHERE unit_id = ?"
    store.execute(sql, (target.value, unit.unit_id))
    return moved


def link_parent(store: Store, child_id: str, parent_id: str, relation: str) -> None:
    sql = "INSERT INTO component_parents (child_unit_id, parent_unit_id, relation) VALUES (?, ?, ?)"
    store.execute(sql, (child_id, parent_id, relation))


def checked_actor(actor: str, at: datetime | None = None) -> str:
    """Every mutation needs an auditable actor and an aware timestamp."""
    cleaned = require_actor(actor)
    if at is not None:
        require_aware(at)
    return cleaned


class ComponentRepository(Repository):
    """Base for preparation repositories: one transaction per mutation."""

    @contextmanager
    def _write(self, actor: str, at: datetime | None = None) -> Iterator[str]:
        cleaned = checked_actor(actor, at)
        with self._store.transaction():
            yield cleaned

    def _fetch(self, unit_id: str) -> ComponentUnit:
        return fetch_unit(self._store, unit_id)

    def _insert(self, unit: ComponentUnit) -> None:
        insert_unit(self._store, unit)

    def _link(self, child_id: str, parent_id: str, relation: str) -> None:
        link_parent(self._store, child_id, parent_id, relation)

    def _move(self, unit: ComponentUnit, target: ComponentStatus) -> ComponentUnit:
        return set_status(self._store, unit, target)

    def _audit(self, actor: str, action: str, unit_id: str, detail: str) -> None:
        self._store.audit(actor, action, "component_unit", unit_id, detail)

    def _checked_id(self, candidate: str) -> str:
        return ensure_new_unit_id(self._store, candidate)


def list_units(
    store: Store,
    *,
    component_type: ComponentType | None = None,
    blood_group: BloodGroup | None = None,
    status: ComponentStatus | None = None,
    donation_id: str | None = None,
    expiring_before: datetime | None = None,
    limit: int = 100,
    offset: int = 0,
) -> Units:
    """Units matching every given filter, earliest expiry first."""
    validate_page(limit, offset)
    if expiring_before is not None:
        require_aware(expiring_before)
    filters: list[tuple[object, str]] = [
        (component_type.value if component_type else None, "component_type = ?"),
        (blood_group.value if blood_group else None, "blood_group = ?"),
        (status.value if status else None, "status = ?"),
        (donation_id, "donation_id = ?"),
        (format_datetime(expiring_before) if expiring_before else None, "expires_at < ?"),
    ]
    active = [(value, sql) for value, sql in filters if value is not None]
    where = " WHERE " + " AND ".join(sql for _, sql in active) if active else ""
    params = (*(value for value, _ in active), limit, offset)
    listed = store.query(
        f"SELECT {UNIT_COLUMNS} FROM component_units{where}"
        " ORDER BY expires_at, unit_id LIMIT ? OFFSET ?",
        params,
    )
    return _units_from_rows(listed)


def units_for_donation(store: Store, donation_id: str) -> Units:
    """Direct units of one donation, including split/cryo descendants.

    A pool containing this donation's platelets is not listed here —
    its donation is null by design; ``trace_unit`` on the pool (or on
    a pooled parent) shows that link.
    """
    if not store.exists("SELECT 1 FROM donations WHERE donation_id = ?", (donation_id,)):
        donation_not_found(donation_id)
    direct = store.query(
        f"SELECT {UNIT_COLUMNS} FROM component_units WHERE donation_id = ?"
        " ORDER BY created_at, unit_id",
        (donation_id,),
    )
    return _units_from_rows(direct)


@dataclass(frozen=True)
class UnitTrace:
    unit: ComponentUnit
    ancestors: Units
    descendants: Units
    source_donation_ids: tuple[str, ...]


ANCESTOR_CTE = (
    "WITH RECURSIVE lineage (unit_id) AS ( SELECT ? UNION"
    " SELECT cp.parent_unit_id FROM component_parents cp"
    " JOIN lineage ON lineage.unit_id = cp.child_unit_id)"
)
_DESCENDANT_CTE = (
    "WITH RECURSIVE lineage (unit_id) AS ( SELECT ? UNION"
    " SELECT cp.child_unit_id FROM component_parents cp"
    " JOIN lineage ON lineage.unit_id = cp.parent_unit_id)"
)


def _lineage(store: Store, unit_id: str, *, ancestors: bool) -> Units:
    cte = ANCESTOR_CTE if ancestors else _DESCENDANT_CTE
    lineage_rows = store.query(
        f"{cte} SELECT {UNIT_COLUMNS} FROM component_units"
        " WHERE unit_id IN (SELECT unit_id FROM lineage) AND unit_id != ?"
        " ORDER BY created_at, unit_id",
        (unit_id, unit_id),
    )
    return _units_from_rows(lineage_rows)


def trace_unit(store: Store, unit_id: str) -> UnitTrace:
    unit = fetch_unit(store, unit_id)
    ancestors = _lineage(store, unit_id, ancestors=True)
    descendants = _lineage(store, unit_id, ancestors=False)
    donations = {
        candidate.donation_id
        for candidate in (unit, *ancestors)
        if candidate.donation_id is not None
    }
    return UnitTrace(
        unit=unit,
        ancestors=ancestors,
        descendants=descendants,
        source_donation_ids=tuple(sorted(donations)),
    )


@dataclass(frozen=True)
class YieldSummaryRow:
    component_type: ComponentType
    status: ComponentStatus
    unit_count: int
    volume_ml: int


@dataclass(frozen=True)
class ComponentSummary:
    by_type_and_status: tuple[YieldSummaryRow, ...]
    discards_by_reason: tuple[tuple[DiscardReason, int], ...]
    total_units: int
    total_volume_ml: int


def yield_summary(store: Store) -> ComponentSummary:
    """Grouped counts and volumes; arithmetic stays in SQL."""
    grouped = store.query(
        "SELECT component_type, status, COUNT(*) AS unit_count,"
        " COALESCE(SUM(volume_ml), 0) AS volume_ml FROM component_units"
        " GROUP BY component_type, status ORDER BY component_type, status"
    )
    rows = tuple(
        YieldSummaryRow(
            component_type=ComponentType.parse(str(row["component_type"])),
            status=ComponentStatus.parse(str(row["status"])),
            unit_count=int(row["unit_count"]),
            volume_ml=int(row["volume_ml"]),
        )
        for row in grouped
    )
    discard_rows = store.query(
        "SELECT discard_reason, COUNT(*) AS unit_count FROM component_units"
        " WHERE status = 'discarded' GROUP BY discard_reason ORDER BY discard_reason"
    )
    totals = store.query_one(
        "SELECT COUNT(*) AS unit_count, COALESCE(SUM(volume_ml), 0) AS volume_ml"
        " FROM component_units"
    )
    return ComponentSummary(
        by_type_and_status=rows,
        discards_by_reason=tuple(
            (DiscardReason.parse(str(row["discard_reason"])), int(row["unit_count"]))
            for row in discard_rows
        ),
        total_units=int(totals["unit_count"]) if totals else 0,
        total_volume_ml=int(totals["volume_ml"]) if totals else 0,
    )
