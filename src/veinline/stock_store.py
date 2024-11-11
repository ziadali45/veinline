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
from veinline.components import ComponentStatus
from veinline.inventory_rows import UNIT_COLUMNS
from veinline.placement import StockUnit
from veinline.records import from_row
from veinline.repository import Repository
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


class StockStore(Repository):
    """Stock-level reads and the expiry sweep over a shared Store."""

    def stock_summary(self, *, now: datetime) -> tuple[StockCellCounts, ...]:
        """Zero-filled grid over every component type and blood group."""
        summary_instant = format_datetime(now)
        summary_rows = self._query(
            "SELECT component_type, blood_group,"
            " SUM(status = 'available' AND expires_at > ?) AS issuable,"
            " SUM(status = 'quarantined' AND expires_at > ?) AS held,"
            " SUM(status IN ('available', 'quarantined') AND expires_at <= ?) AS awaiting"
            " FROM component_units WHERE status IN ('available', 'quarantined')"
            " GROUP BY component_type, blood_group",
            (summary_instant, summary_instant, summary_instant))
        found_cells = {(ComponentType.parse(str(summary_row["component_type"])),
                        BloodGroup.parse(str(summary_row["blood_group"]))): summary_row
                       for summary_row in summary_rows}
        cells: list[StockCellCounts] = []
        for component in ComponentType:
            for group in BloodGroup:
                cell_row = found_cells.get((component, group))
                cells.append(StockCellCounts(
                    component, group,
                    int(cell_row["issuable"]) if cell_row is not None else 0,
                    int(cell_row["held"]) if cell_row is not None else 0,
                    int(cell_row["awaiting"]) if cell_row is not None else 0))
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
        fefo_sql = (f"SELECT {UNIT_COLUMNS} FROM component_units WHERE status = 'available'"
                    " AND component_type = ? AND expires_at > ?")
        fefo_params: tuple[object, ...] = (component_type.value, format_datetime(now))
        if recipient_group is not None:
            donor_groups = [donor_group.value for donor_group
                            in compatible_donor_groups(recipient_group, component_type)]
            fefo_sql += " AND blood_group IN (SELECT value FROM json_each(?))"
            fefo_params += (json.dumps(donor_groups),)
        fefo_rows = self._query(fefo_sql + " ORDER BY expires_at, unit_id LIMIT ?",
                                (*fefo_params, limit))
        return tuple(from_row(StockUnit, fefo_row) for fefo_row in fefo_rows)

    def expiring_within(
        self, *, hours: int, now: datetime, limit: int = 100
    ) -> tuple[StockUnit, ...]:
        """Available/quarantined units expiring in ``(now, now+hours]``."""
        window = require_int_range(hours, "hours", minimum=1, maximum=MAX_EXPIRY_WINDOW_HOURS)
        validate_page(limit, 0)
        expiring_rows = self._query(
            f"SELECT {UNIT_COLUMNS} FROM component_units"
            " WHERE status IN ('available', 'quarantined')"
            " AND expires_at > ? AND expires_at <= ? ORDER BY expires_at, unit_id LIMIT ?",
            (format_datetime(now), format_datetime(now + timedelta(hours=window)), limit))
        return tuple(from_row(StockUnit, expiring_row) for expiring_row in expiring_rows)

    def expired_sweep(self, *, actor: str, now: datetime) -> tuple[str, ...]:
        """Expire every quarantined/available unit past its expiry.

        Location is kept (the unit still physically sits there until
        moved to quarantine for disposal) and no movement row is
        written, because nothing moved; each unit gets an audit row.
        Idempotent: swept units leave the candidate statuses, so a
        second sweep at the same instant returns nothing.
        """
        swept: list[str] = []
        with self._write(actor) as sweeper:
            stale_rows = self._query(
                "SELECT unit_id, status, expires_at FROM component_units"
                " WHERE status IN ('available', 'quarantined') AND expires_at <= ?"
                " ORDER BY expires_at, unit_id", (format_datetime(now),))
            for stale_row in stale_rows:
                unit_id = str(stale_row["unit_id"])
                self._update("component_units", unit_id, {"status": "expired"})
                expire_detail = (f"{stale_row['status']} -> expired;"
                                 f" expiry {stale_row['expires_at']}")
                self._audit(sweeper, "inventory.expire", "component_unit", unit_id, expire_detail)
                swept.append(unit_id)
        return tuple(swept)

    def unit_status_counts(self) -> dict[ComponentStatus, int]:
        """Whole-service unit counts by status, zero-filled."""
        status_rows = self._query(
            "SELECT status, COUNT(*) AS units FROM component_units GROUP BY status")
        counted = {ComponentStatus.parse(str(status_row["status"])): int(status_row["units"])
                   for status_row in status_rows}
        return {status: counted.get(status, 0) for status in ComponentStatus}
