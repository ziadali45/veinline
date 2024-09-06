"""Persistence for issuing reserved units to a hospital.

Issue is atomic: every allocation on the issue note passes its checks
(reservation still valid, unit still reserved, crossmatch or group
rules satisfied, shelf life remaining) or none of them move. Issuing
a subset of an order's reservations is explicit partial fulfilment;
the order status then shows partially issued until the rest follow.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.allocation import Allocation, AllocationStatus
from veinline.allocation_store import AllocationStore
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.crossmatch_store import CrossmatchStore
from veinline.failures import block
from veinline.order_store import OrderDetail, OrderStore
from veinline.repository import (
    Repository,
    chosen,
    get_record,
    insert_record,
    page_records,
    require_new,
)
from veinline.store import Store
from veinline.timeutil import utc_now
from veinline.validation import require_identifier


@dataclass(frozen=True)
class IssueNote:
    issue_id: str
    order_id: str
    hospital_id: str
    issued_at: datetime
    issued_by: str
    notes: str = ""


@dataclass(frozen=True)
class IssueOutcome:
    issue: IssueNote
    allocations: tuple[Allocation, ...]
    order: OrderDetail


class IssueStore(Repository):
    """Issue notes over a shared store."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._allocations = AllocationStore(store)
        self._crossmatches = CrossmatchStore(store)
        self._orders = OrderStore(store)

    def _issue_candidates(
        self, order_id: str, allocation_ids: tuple[str, ...] | None
    ) -> tuple[Allocation, ...]:
        reserved = self._allocations.list_allocations(
            order_id=order_id, status=AllocationStatus.RESERVED, limit=1000
        )
        if allocation_ids is None:
            return reserved
        if len(set(allocation_ids)) != len(allocation_ids):
            block("allocation ids must not repeat on an issue", "duplicate_allocation")
        by_id = {allocation.allocation_id: allocation for allocation in reserved}
        missing = [item for item in allocation_ids if item not in by_id]
        if missing:
            block(
                f"allocations not reserved for {order_id}: {', '.join(missing)}",
                "allocation_not_reserved",
            )
        return tuple(by_id[item] for item in allocation_ids)

    def _check_issuable(self, allocation: Allocation, moment: datetime) -> None:
        if allocation.reservation_expires_at <= moment:
            block(
                f"reservation {allocation.allocation_id} lapsed at"
                f" {allocation.reservation_expires_at.isoformat()}",
                "reservation_expired",
            )
        unit = fetch_unit(self._store, allocation.unit_id)
        if unit.status is not ComponentStatus.RESERVED:
            block(f"unit {unit.unit_id} is {unit.status.value}, not reserved", "unit_not_reserved")
        line = self._orders.get_line(allocation.line_id)
        refusal = self._crossmatches.issue_refusal(allocation, line, unit, at=moment)
        if refusal is not None:
            block(f"unit {unit.unit_id} cannot be issued: {refusal}", refusal)

    def issue_order(
        self,
        order_id: str,
        *,
        actor: str,
        at: datetime | None = None,
        allocation_ids: tuple[str, ...] | None = None,
        issue_id: str | None = None,
        notes: str = "",
    ) -> IssueOutcome:
        moment = at or utc_now()
        with self._write(actor, at=moment) as issuer:
            detail = self._orders.get_order(order_id)
            candidates = self._issue_candidates(order_id, allocation_ids)
            if not candidates:
                block(f"order {order_id} has no reserved units to issue", "nothing_to_issue")
            for allocation in candidates:
                self._check_issuable(allocation, moment)
            note = IssueNote(
                issue_id=require_identifier(
                    issue_id or f"ISS-{order_id}-{moment:%Y%m%d%H%M%S}", "issue_id"
                ),
                order_id=order_id,
                hospital_id=detail.order.hospital_id,
                issued_at=moment,
                issued_by=issuer,
                notes=notes.strip(),
            )
            require_new(self._store, "issues", note.issue_id, "duplicate_issue")
            insert_record(self._store, "issues", note)
            for allocation in candidates:
                self._store.execute(
                    "INSERT INTO issue_units (issue_id, allocation_id, unit_id, line_id)"
                    " VALUES (?, ?, ?, ?)",
                    (
                        note.issue_id,
                        allocation.allocation_id,
                        allocation.unit_id,
                        allocation.line_id,
                    ),
                )
                self._store.execute(
                    "UPDATE allocations SET status = 'issued' WHERE allocation_id = ?",
                    (allocation.allocation_id,),
                )
                self._store.execute(
                    "UPDATE component_units SET status = 'issued', location_id = NULL"
                    " WHERE unit_id = ? AND status = 'reserved'",
                    (allocation.unit_id,),
                )
            units = ", ".join(allocation.unit_id for allocation in candidates)
            self._audit(
                issuer, "issue.create", "issue", note.issue_id, f"{len(candidates)} units: {units}"
            )
            self._orders.refresh_status(order_id, actor=issuer)
        return IssueOutcome(
            issue=note,
            allocations=tuple(
                self._allocations.get_allocation(item.allocation_id) for item in candidates
            ),
            order=self._orders.get_order(order_id),
        )

    def get_issue(self, issue_id: str) -> IssueNote:
        return get_record(self._store, "issues", issue_id, "issue_not_found", IssueNote)

    def issue_units(self, issue_id: str) -> tuple[Allocation, ...]:
        self.get_issue(issue_id)
        rows = self._store.query(
            "SELECT allocation_id FROM issue_units WHERE issue_id = ? ORDER BY allocation_id",
            (issue_id,),
        )
        return tuple(self._allocations.get_allocation(str(row["allocation_id"])) for row in rows)

    def list_issues(
        self,
        *,
        order_id: str | None = None,
        hospital_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[IssueNote, ...]:
        candidates: list[tuple[str, object]] = [
            ("order_id = ?", order_id),
            ("hospital_id = ?", hospital_id),
        ]
        return page_records(
            self._store,
            "issues",
            chosen(candidates),
            "issued_at, issue_id",
            (limit, offset),
            record_type=IssueNote,
        )
