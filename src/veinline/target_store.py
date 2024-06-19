"""Stock targets and shortage reporting.

Targets are service policy: how many issuable units of each component
type and blood group should be on the shelf. The shortage report joins
targets with issuable counts (available and not past expiry) in one
grouped query.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from veinline.blood import BloodGroup, ComponentType
from veinline.errors import ValidationError
from veinline.stock import StockAssessment, assess_stock
from veinline.store import Store, require_actor
from veinline.timeutil import format_datetime
from veinline.validation import require_int_range

MAX_TARGET_UNITS = 100_000


@dataclass(frozen=True)
class StockTarget:
    component_type: ComponentType
    blood_group: BloodGroup
    target_units: int


def _target_from_row(row: sqlite3.Row) -> StockTarget:
    return StockTarget(
        component_type=ComponentType.parse(str(row["component_type"])),
        blood_group=BloodGroup.parse(str(row["blood_group"])),
        target_units=int(row["target_units"]),
    )


class TargetStore:
    """Stock targets over a shared :class:`Store`."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def set_target(
        self,
        component_type: ComponentType,
        blood_group: BloodGroup,
        target_units: int,
        *,
        actor: str,
    ) -> StockTarget:
        setter = require_actor(actor)
        checked = require_int_range(
            target_units, "target_units", minimum=0, maximum=MAX_TARGET_UNITS
        )
        with self._store.transaction():
            target_sql = (
                "INSERT INTO stock_targets (component_type, blood_group, target_units)"
                " VALUES (?, ?, ?) ON CONFLICT (component_type, blood_group)"
                " DO UPDATE SET target_units = excluded.target_units"
            )
            self._store.execute(target_sql, (component_type.value, blood_group.value, checked))
            target_key = f"{component_type.value}:{blood_group.value}"
            self._store.audit(
                setter, "inventory.target_set", "stock_target", target_key, f"target {checked}"
            )
        return StockTarget(component_type, blood_group, checked)

    def list_targets(self) -> tuple[StockTarget, ...]:
        target_rows = self._store.query(
            "SELECT component_type, blood_group, target_units FROM stock_targets"
            " ORDER BY component_type, blood_group"
        )
        return tuple(_target_from_row(r) for r in target_rows)

    def shortage_report(self, *, now: datetime) -> StockAssessment:
        """Targets joined with issuable counts in one grouped query."""
        shortage_rows = self._store.query(
            "SELECT t.component_type, t.blood_group, t.target_units,"
            " COUNT(u.unit_id) AS issuable FROM stock_targets t"
            " LEFT JOIN component_units u ON u.component_type = t.component_type"
            " AND u.blood_group = t.blood_group AND u.status = 'available'"
            " AND u.expires_at > ? GROUP BY t.component_type, t.blood_group, t.target_units",
            (format_datetime(now),),
        )
        if not shortage_rows:
            raise ValidationError("no stock targets set", code="no_stock_targets")
        available = {
            (
                ComponentType.parse(str(r["component_type"])),
                BloodGroup.parse(str(r["blood_group"])),
            ): int(r["issuable"])
            for r in shortage_rows
        }
        targets = {
            (
                ComponentType.parse(str(r["component_type"])),
                BloodGroup.parse(str(r["blood_group"])),
            ): int(r["target_units"])
            for r in shortage_rows
        }
        return assess_stock(available, targets)
