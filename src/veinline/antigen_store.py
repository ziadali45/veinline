"""Persistence for unit antigen typing.

A typing result may be corrected by re-typing, except while the unit
is reserved for a patient who required that antigen negative: changing
the result under a live reservation would silently invalidate the
allocation, so the correction waits until the reservation ends.
"""

from __future__ import annotations

from veinline.allocation import UnitAntigenResult, validate_antigen_result
from veinline.component_records import fetch_unit
from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import format_datetime


class AntigenStore(Repository):
    """Antigen typing results over a shared store."""

    def record_antigen_result(self, result: UnitAntigenResult, *, actor: str) -> UnitAntigenResult:
        checked = validate_antigen_result(result)
        with self._write(actor, at=checked.tested_at) as recorder:
            fetch_unit(self._store, checked.unit_id)
            existing = self._store.query_one(
                "SELECT negative FROM unit_antigen_results WHERE unit_id = ? AND antigen = ?",
                (checked.unit_id, checked.antigen),
            )
            if existing is not None and bool(existing["negative"]) is not checked.negative:
                held = self._store.exists(
                    "SELECT 1 FROM allocations WHERE unit_id = ? AND status = 'reserved'",
                    (checked.unit_id,),
                )
                if held:
                    block(
                        f"unit {checked.unit_id} is reserved; antigen result is locked",
                        "antigen_result_locked",
                    )
            self._store.execute(
                "INSERT INTO unit_antigen_results"
                " (unit_id, antigen, negative, tested_at, tested_by)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (unit_id, antigen) DO UPDATE SET"
                " negative = excluded.negative, tested_at = excluded.tested_at,"
                " tested_by = excluded.tested_by",
                (
                    checked.unit_id,
                    checked.antigen,
                    int(checked.negative),
                    format_datetime(checked.tested_at),
                    checked.tested_by,
                ),
            )
            verdict = "negative" if checked.negative else "positive"
            self._audit(
                recorder,
                "unit.antigen_typed",
                "component_unit",
                checked.unit_id,
                f"{checked.antigen} {verdict}",
            )
        return checked

    def antigen_results(self, unit_id: str) -> tuple[UnitAntigenResult, ...]:
        fetch_unit(self._store, unit_id)
        rows = self._store.query(
            "SELECT unit_id, antigen, negative, tested_at, tested_by"
            " FROM unit_antigen_results WHERE unit_id = ? ORDER BY antigen",
            (unit_id,),
        )
        return tuple(from_row(UnitAntigenResult, row) for row in rows)
