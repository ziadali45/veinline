"""Persistence for allocation: reserving units against order lines.

Allocation runs inside one transaction and re-reads candidate units
there, so two allocations cannot reserve the same unit: the guarded
status update (available -> reserved) is the lock, and a unit that
changed underneath fails the whole allocation rather than being
double-booked. A shortfall is a partial answer carried in the outcome,
never a silent short-shipment.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

from veinline.allocation import (
    Allocation,
    AllocationStatus,
    CandidateUnit,
    choose_units,
    reservation_expiry,
)
from veinline.blood import BloodGroup, compatible_donor_groups
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.failures import block
from veinline.order_store import OrderDetail, OrderStore
from veinline.orders import OrderLine, OrderStatus
from veinline.repository import Repository, page_records
from veinline.store import Store
from veinline.timeutil import format_datetime, stored_datetime, utc_now


@dataclass(frozen=True)
class LineShortage:
    line_id: str
    requested: int
    allocated_now: int
    shortfall: int


@dataclass(frozen=True)
class AllocationOutcome:
    order: OrderDetail
    allocations: tuple[Allocation, ...]
    shortages: tuple[LineShortage, ...]

    @property
    def complete(self) -> bool:
        return all(shortage.shortfall == 0 for shortage in self.shortages)


class AllocationStore(Repository):
    """Allocations over a shared store, composing order status refresh."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._orders = OrderStore(store)

    # -- candidate selection ---------------------------------------------

    def _candidates(self, line: OrderLine, at: datetime) -> tuple[CandidateUnit, ...]:
        groups = compatible_donor_groups(line.patient_group, line.component_type)
        candidate_rows = self._query(
            "SELECT unit_id, blood_group, expires_at, irradiated_at, washed_at"
            " FROM component_units WHERE status = 'available'"
            " AND component_type = ? AND expires_at > ?"
            " AND blood_group IN (SELECT value FROM json_each(?))"
            " ORDER BY expires_at, unit_id",
            (line.component_type.value, format_datetime(at),
             json.dumps([group.value for group in groups])),
        )
        negatives: dict[str, set[str]] = {}
        if line.required_antigens:
            typed_rows = self._query(
                "SELECT unit_id, antigen FROM unit_antigen_results"
                " WHERE negative = 1 AND antigen IN (SELECT value FROM json_each(?))",
                (json.dumps(list(line.required_antigens)),),
            )
            for typed_row in typed_rows:
                typed_unit = str(typed_row["unit_id"])
                negatives.setdefault(typed_unit, set()).add(str(typed_row["antigen"]))
        return tuple(
            CandidateUnit(
                unit_id=str(candidate_row["unit_id"]),
                component_type=line.component_type,
                blood_group=BloodGroup.parse(str(candidate_row["blood_group"])),
                expires_at=stored_datetime(str(candidate_row["expires_at"])),
                irradiated=candidate_row["irradiated_at"] is not None,
                washed=candidate_row["washed_at"] is not None,
                antigen_negative=frozenset(negatives.get(str(candidate_row["unit_id"]), set())),
            )
            for candidate_row in candidate_rows
        )

    # -- allocation -------------------------------------------------------

    def _next_allocation_id(self, line_id: str) -> str:
        sequence = self._count("SELECT COUNT(*) FROM allocations WHERE line_id = ?", (line_id,)) + 1
        while self._exists("SELECT 1 FROM allocations WHERE allocation_id = ?",
                           (f"AL-{line_id}-{sequence}",)):
            sequence += 1
        return f"AL-{line_id}-{sequence}"

    def allocate_order(
        self, order_id: str, *, actor: str, at: datetime | None = None
    ) -> AllocationOutcome:
        allocated_at = at or utc_now()
        made: list[Allocation] = []
        shortages: list[LineShortage] = []
        with self._write(actor, at=allocated_at) as allocator:
            detail = self._orders.get_order(order_id)
            if detail.order.status in (OrderStatus.CANCELLED, OrderStatus.COMPLETED):
                block(f"order {order_id} is {detail.order.status.value}", "order_not_open")
            for line in detail.lines:
                progress = detail.progress_for(line.line_id)
                needed = progress.shortfall
                if needed == 0:
                    shortages.append(LineShortage(line.line_id, 0, 0, 0))
                    continue
                selection = choose_units(
                    self._candidates(line, allocated_at), line, quantity=needed, at=allocated_at
                )
                for candidate in selection.chosen:
                    made.append(self._reserve(detail, line, candidate, allocator, allocated_at))
                shortages.append(
                    LineShortage(line.line_id, needed, len(selection.chosen), selection.shortfall)
                )
            summary = f"{len(made)} reserved, {sum(s.shortfall for s in shortages)} short"
            self._audit(allocator, "order.allocate", "hospital_order", order_id, summary)
            self._orders.refresh_status(order_id, actor=allocator)
        return AllocationOutcome(
            order=self._orders.get_order(order_id),
            allocations=tuple(made),
            shortages=tuple(shortages),
        )

    def _reserve(
        self,
        detail: OrderDetail,
        line: OrderLine,
        candidate: CandidateUnit,
        actor: str,
        allocated_at: datetime,
    ) -> Allocation:
        changed = self._execute(
            "UPDATE component_units SET status = 'reserved'"
            " WHERE unit_id = ? AND status = 'available'",
            (candidate.unit_id,),
        )
        if changed != 1:
            block(f"unit {candidate.unit_id} is no longer available", "unit_not_available")
        allocation = Allocation(
            allocation_id=self._next_allocation_id(line.line_id),
            line_id=line.line_id,
            order_id=detail.order.order_id,
            unit_id=candidate.unit_id,
            status=AllocationStatus.RESERVED,
            exact_group=candidate.exact_for_line,
            allocated_at=allocated_at,
            reservation_expires_at=reservation_expiry(detail.order.urgency, allocated_at),
            allocated_by=actor,
        )
        self._insert("allocations", allocation)
        kind = "exact" if allocation.exact_group else "substitute"
        self._audit(actor, "allocation.reserve", "allocation", allocation.allocation_id,
                    f"{candidate.unit_id} {candidate.blood_group.value} {kind} for {line.line_id}")
        return allocation

    def get_allocation(self, allocation_id: str) -> Allocation:
        return self._get("allocations", allocation_id, "allocation_not_found", Allocation)

    def list_allocations(
        self,
        *,
        order_id: str | None = None,
        status: AllocationStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[Allocation, ...]:
        return self._page("allocations", {"order_id": order_id, "status": status},
                          "allocated_at, allocation_id", Allocation, limit=limit, offset=offset)

    # -- release and expiry ------------------------------------------------

    def _end_reservation(
        self,
        allocation: Allocation,
        target: AllocationStatus,
        *,
        actor: str,
        at: datetime,
        reason: str,
    ) -> Allocation:
        freed = self._execute(
            "UPDATE component_units SET status = 'available'"
            " WHERE unit_id = ? AND status = 'reserved'",
            (allocation.unit_id,),
        )
        if freed != 1:
            # The unit left the reserved state by another path (discard
            # or expiry while held). Ending the reservation is still
            # right, but only for a terminal unit; anything else means
            # the records disagree and must not be papered over.
            unit = fetch_unit(self._store, allocation.unit_id)
            if unit.status not in (ComponentStatus.DISCARDED, ComponentStatus.EXPIRED):
                block(
                    f"unit {unit.unit_id} is {unit.status.value}, not reserved",
                    "unit_not_reserved",
                )
        self._update("allocations", allocation.allocation_id, {
            "status": target.value, "released_at": format_datetime(at), "release_reason": reason})
        self._audit(actor, f"allocation.{target.value}", "allocation", allocation.allocation_id,
                    f"{allocation.unit_id} {reason}".strip())
        return self.get_allocation(allocation.allocation_id)

    def release_allocation(
        self, allocation_id: str, *, actor: str, reason: str, at: datetime | None = None
    ) -> Allocation:
        if not reason.strip():
            block("releasing a reservation requires a reason", "release_reason_required")
        released_at = at or utc_now()
        with self._write(actor, at=released_at) as releaser:
            allocation = self.get_allocation(allocation_id)
            if allocation.status is not AllocationStatus.RESERVED:
                block(
                    f"allocation {allocation_id} is {allocation.status.value}",
                    "allocation_not_reserved",
                )
            ended = self._end_reservation(
                allocation, AllocationStatus.RELEASED, actor=releaser,
                at=released_at, reason=reason.strip())
            self._orders.refresh_status(allocation.order_id, actor=releaser)
        return ended

    def expire_reservations(
        self, *, actor: str, at: datetime | None = None
    ) -> tuple[Allocation, ...]:
        """Release every reservation whose window has lapsed."""
        expired_at = at or utc_now()
        ended: list[Allocation] = []
        with self._write(actor, at=expired_at) as sweeper:
            # _page only filters by equality; expiry needs the <= bound.
            lapsed = page_records(
                self._store, "allocations",
                [("status = ?", AllocationStatus.RESERVED.value),
                 ("reservation_expires_at <= ?", format_datetime(expired_at))],
                "reservation_expires_at, allocation_id", (1000, 0), record_type=Allocation)
            for allocation in lapsed:
                ended.append(self._end_reservation(
                    allocation, AllocationStatus.EXPIRED, actor=sweeper,
                    at=expired_at, reason="reservation window lapsed"))
            for order_id in sorted({allocation.order_id for allocation in ended}):
                self._orders.refresh_status(order_id, actor=sweeper)
        return tuple(ended)
