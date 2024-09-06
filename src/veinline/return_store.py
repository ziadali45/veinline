"""Persistence for units returned from hospitals.

A returned unit always lands in return quarantine first. The return
assessment (window, seal, temperature evidence, shelf life) decides
whether it may be re-released to stock; a refused return can only be
discarded. The decision and its reason are stored on the return
record, so re-release never re-litigates facts that may have changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus, DiscardReason, validate_discard
from veinline.failures import block
from veinline.location_store import LocationStore
from veinline.placement import require_placement
from veinline.repository import (
    Repository,
    chosen,
    get_record,
    insert_record,
    page_records,
    require_new,
)
from veinline.store import Store
from veinline.timeutil import stored_datetime, utc_now
from veinline.transport import ReturnFacts, assess_return
from veinline.validation import require_identifier


@dataclass(frozen=True)
class UnitReturn:
    return_id: str
    unit_id: str
    allocation_id: str
    hospital_id: str
    issued_at: datetime
    returned_at: datetime
    seal_intact: bool
    minimum_celsius: float | None
    maximum_celsius: float | None
    outcome: str
    reason_code: str
    detail: str
    status: str
    received_by: str
    notes: str = ""

    @property
    def accepted(self) -> bool:
        return self.outcome == "accepted"


class ReturnStore(Repository):
    """Unit returns over a shared store."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._locations = LocationStore(store)

    def record_return(
        self,
        unit_id: str,
        *,
        actor: str,
        returned_at: datetime | None = None,
        seal_intact: bool,
        minimum_celsius: float | None = None,
        maximum_celsius: float | None = None,
        return_id: str | None = None,
        notes: str = "",
    ) -> UnitReturn:
        moment = returned_at or utc_now()
        with self._write(actor, at=moment) as receiver:
            unit = fetch_unit(self._store, unit_id)
            if unit.status is not ComponentStatus.ISSUED:
                block(
                    f"unit {unit_id} is {unit.status.value}, not issued",
                    "unit_not_issued",
                )
            origin = self._store.query_one(
                "SELECT a.allocation_id, i.hospital_id, i.issued_at"
                " FROM allocations a JOIN issue_units iu"
                " ON iu.allocation_id = a.allocation_id"
                " JOIN issues i ON i.issue_id = iu.issue_id"
                " WHERE a.unit_id = ? AND a.status = 'issued'"
                " ORDER BY i.issued_at DESC LIMIT 1",
                (unit_id,),
            )
            if origin is None:
                block(f"unit {unit_id} has no issue record", "issue_not_found")
            issued_at = stored_datetime(str(origin["issued_at"]))
            decision = assess_return(
                ReturnFacts(
                    component_type=unit.component_type,
                    issued_at=issued_at,
                    returned_at=moment,
                    unit_expires_at=unit.expires_at,
                    seal_intact=seal_intact,
                    minimum_celsius=minimum_celsius,
                    maximum_celsius=maximum_celsius,
                )
            )
            record = UnitReturn(
                return_id=require_identifier(
                    return_id or f"RET-{unit_id}-{moment:%Y%m%d%H%M%S}", "return_id"
                ),
                unit_id=unit_id,
                allocation_id=str(origin["allocation_id"]),
                hospital_id=str(origin["hospital_id"]),
                issued_at=issued_at,
                returned_at=moment,
                seal_intact=seal_intact,
                minimum_celsius=minimum_celsius,
                maximum_celsius=maximum_celsius,
                outcome="accepted" if decision.reenter_stock else "refused",
                reason_code=decision.reason_code,
                detail=decision.detail,
                status="pending_release",
                received_by=receiver,
                notes=notes.strip(),
            )
            require_new(self._store, "unit_returns", record.return_id, "duplicate_return")
            insert_record(self._store, "unit_returns", record)
            self._store.execute(
                "UPDATE component_units SET status = 'return_quarantine', location_id = NULL"
                " WHERE unit_id = ? AND status = 'issued'",
                (unit_id,),
            )
            self._audit(
                receiver,
                "unit.return",
                "component_unit",
                unit_id,
                f"from {record.hospital_id}: {record.outcome} ({record.reason_code})",
            )
        return self.get_return(record.return_id)

    def get_return(self, return_id: str) -> UnitReturn:
        return get_record(self._store, "unit_returns", return_id, "return_not_found", UnitReturn)

    def list_returns(
        self,
        *,
        hospital_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[UnitReturn, ...]:
        candidates: list[tuple[str, object]] = [
            ("hospital_id = ?", hospital_id),
            ("status = ?", status),
        ]
        return page_records(
            self._store,
            "unit_returns",
            chosen(candidates),
            "returned_at, return_id",
            (limit, offset),
            record_type=UnitReturn,
        )

    def _pending_return(self, return_id: str) -> UnitReturn:
        record = self.get_return(return_id)
        if record.status != "pending_release":
            block(f"return {return_id} is {record.status}", "return_not_pending")
        return record

    def release_return(
        self, return_id: str, location_id: str, *, actor: str, at: datetime | None = None
    ) -> UnitReturn:
        """Re-release an accepted return into available stock."""
        moment = at or utc_now()
        with self._write(actor, at=moment) as releaser:
            record = self._pending_return(return_id)
            if not record.accepted:
                block(
                    f"return {return_id} was refused ({record.reason_code}); discard it",
                    "return_refused",
                )
            unit = fetch_unit(self._store, record.unit_id)
            if unit.expires_at <= moment:
                block(f"unit {unit.unit_id} expired in quarantine", "component_expired")
            location = self._locations.get_location(location_id)
            require_placement(
                ComponentStatus.AVAILABLE, unit.component_type, location, unit_id=unit.unit_id
            )
            if self._locations.stored_unit_count(location_id) >= location.capacity_units:
                block(f"location {location_id} is at capacity", "location_full")
            self._store.execute(
                "UPDATE component_units SET status = 'available', location_id = ?"
                " WHERE unit_id = ? AND status = 'return_quarantine'",
                (location_id, unit.unit_id),
            )
            self._store.execute(
                "UPDATE unit_returns SET status = 'released' WHERE return_id = ?",
                (return_id,),
            )
            self._audit(
                releaser,
                "unit.return_released",
                "component_unit",
                unit.unit_id,
                f"back to stock in {location_id}",
            )
        return self.get_return(return_id)

    def discard_return(
        self,
        return_id: str,
        *,
        actor: str,
        reason: DiscardReason,
        notes: str = "",
        at: datetime | None = None,
    ) -> UnitReturn:
        moment = at or utc_now()
        cleaned_notes = validate_discard(reason, notes)
        with self._write(actor, at=moment) as discarder:
            record = self._pending_return(return_id)
            unit = fetch_unit(self._store, record.unit_id)
            merged_notes = "; ".join(part for part in (unit.notes, cleaned_notes) if part)
            self._store.execute(
                "UPDATE component_units SET status = 'discarded', discard_reason = ?,"
                " location_id = NULL, notes = ? WHERE unit_id = ?"
                " AND status = 'return_quarantine'",
                (reason.value, merged_notes, unit.unit_id),
            )
            self._store.execute(
                "UPDATE unit_returns SET status = 'discarded' WHERE return_id = ?",
                (return_id,),
            )
            self._audit(
                discarder,
                "unit.return_discarded",
                "component_unit",
                unit.unit_id,
                f"{reason.value} after return {record.reason_code}",
            )
        return self.get_return(return_id)
