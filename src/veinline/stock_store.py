"""Stock queries: summary grid, FEFO issue lists, expiry sweep.

"Available" in every count here means issuable: status ``available``
*and* not past expiry by the clock. A unit whose expiry passed while
its status still says available is counted separately as awaiting the
sweep, never as stock that could be issued.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from veinline.blood import BloodGroup, ComponentType, compatible_donor_groups
from veinline.inventory_rows import UNIT_COLUMNS, unit_from_row
from veinline.placement import StockUnit, UnitStatus
from veinline.store import Store, require_actor
from veinline.timeutil import format_datetime
from veinline.validation import require_int_range, validate_page

MAX_EXPIRY_WINDOW_HOURS = 24 * 366


@dataclass(frozen=True)
class StockCellCounts:
    component_type: ComponentType
    blood_group: BloodGroup
    available: int
    quarantined: int
    expired_awaiting_sweep: int


class StockStore:
    """Stock-level reads and the expiry sweep over a shared Store."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def stock_summary(self, *, now: datetime) -> tuple[StockCellCounts, ...]:
        """Zero-filled grid over every component type and blood group."""
        moment = format_datetime(now)
        summary_rows = self._store.query(
            "SELECT component_type, blood_group,"
            " SUM(status = 'available' AND expires_at > ?) AS issuable,"
            " SUM(status = 'quarantined' AND expires_at > ?) AS held,"
            " SUM(status IN ('available', 'quarantined') AND expires_at <= ?) AS awaiting"
            " FROM component_units WHERE status IN ('available', 'quarantined')"
            " GROUP BY component_type, blood_group",
            (moment, moment, moment),
        )
        found = {
            (
                ComponentType.parse(str(r["component_type"])),
                BloodGroup.parse(str(r["blood_group"])),
            ): r
            for r in summary_rows
        }
        cells: list[StockCellCounts] = []
        for component in ComponentType:
            for group in BloodGroup:
                row = found.get((component, group))
                cells.append(
                    StockCellCounts(
                        component_type=component,
                        blood_group=group,
                        available=int(row["issuable"]) if row is not None else 0,
                        quarantined=int(row["held"]) if row is not None else 0,
                        expired_awaiting_sweep=int(row["awaiting"]) if row is not None else 0,
                    )
                )
        return tuple(cells)

    def fefo_list(
        self,
        component_type: ComponentType,
        *,
        recipient_group: BloodGroup | None = None,
        now: datetime,
        limit: int = 20,
    ) -> tuple[StockUnit, ...]:
        """Issuable units of a type, earliest expiry first.

        With a recipient group, only donor groups compatible for this
        component type are returned. Units past expiry by the clock
        are excluded even if the sweep has not run yet.
        """
        validate_page(limit, 0)
        base = (
            f"SELECT {UNIT_COLUMNS} FROM component_units WHERE status = 'available'"
            " AND component_type = ? AND expires_at > ?"
        )
        if recipient_group is None:
            fefo_rows = self._store.query(
                base + " ORDER BY expires_at, unit_id LIMIT ?",
                (component_type.value, format_datetime(now), limit),
            )
        else:
            groups = [g.value for g in compatible_donor_groups(recipient_group, component_type)]
            fefo_rows = self._store.query(
                base + " AND blood_group IN (SELECT value FROM json_each(?))"
                " ORDER BY expires_at, unit_id LIMIT ?",
                (component_type.value, format_datetime(now), json.dumps(groups), limit),
            )
        return tuple(unit_from_row(row) for row in fefo_rows)

    def expiring_within(
        self, *, hours: int, now: datetime, limit: int = 100
    ) -> tuple[StockUnit, ...]:
        """Available/quarantined units expiring in ``(now, now+hours]``."""
        window = require_int_range(hours, "hours", minimum=1, maximum=MAX_EXPIRY_WINDOW_HOURS)
        validate_page(limit, 0)
        expiring_rows = self._store.query(
            f"SELECT {UNIT_COLUMNS} FROM component_units"
            " WHERE status IN ('available', 'quarantined')"
            " AND expires_at > ? AND expires_at <= ? ORDER BY expires_at, unit_id LIMIT ?",
            (format_datetime(now), format_datetime(now + timedelta(hours=window)), limit),
        )
        return tuple(unit_from_row(row) for row in expiring_rows)

    def expired_sweep(self, *, actor: str, now: datetime) -> tuple[str, ...]:
        """Expire every quarantined/available unit past its expiry.

        Location is kept (the unit still physically sits there until
        moved to quarantine for disposal) and no movement row is
        written, because nothing moved; each unit gets an audit row.
        Idempotent: swept units leave the candidate statuses, so a
        second sweep at the same instant returns nothing.
        """
        sweeper = require_actor(actor)
        swept: list[str] = []
        with self._store.transaction():
            stale_rows = self._store.query(
                "SELECT unit_id, status, expires_at FROM component_units"
                " WHERE status IN ('available', 'quarantined') AND expires_at <= ?"
                " ORDER BY expires_at, unit_id",
                (format_datetime(now),),
            )
            for row in stale_rows:
                unit_id = str(row["unit_id"])
                expire_sql = "UPDATE component_units SET status = 'expired' WHERE unit_id = ?"
                self._store.execute(expire_sql, (unit_id,))
                expire_detail = f"{row['status']} -> expired; expiry {row['expires_at']}"
                self._store.audit(
                    sweeper, "inventory.expire", "component_unit", unit_id, expire_detail
                )
                swept.append(unit_id)
        return tuple(swept)

    def unit_status_counts(self) -> dict[UnitStatus, int]:
        """Whole-service unit counts by status, zero-filled."""
        status_rows = self._store.query(
            "SELECT status, COUNT(*) AS units FROM component_units GROUP BY status"
        )
        found = {UnitStatus.parse(str(r["status"])): int(r["units"]) for r in status_rows}
        return {status: found.get(status, 0) for status in UnitStatus}
