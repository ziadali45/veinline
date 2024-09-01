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
from veinline.repository import chosen, get_record, insert_record, page_records
from veinline.store import Repository, Store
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
        rows = self._store.query(
            "SELECT unit_id, blood_group, expires_at, irradiated_at, washed_at"
            " FROM component_units WHERE status = 'available'"
            " AND component_type = ? AND expires_at > ?"
            " AND blood_group IN (SELECT value FROM json_each(?))"
            " ORDER BY expires_at, unit_id",
            (
                line.component_type.value,
                format_datetime(at),
                json.dumps([group.value for group in groups]),
            ),
        )
        negatives: dict[str, set[str]] = {}
        if line.required_antigens:
            typed = self._store.query(
                "SELECT unit_id, antigen FROM unit_antigen_results"
                " WHERE negative = 1 AND antigen IN (SELECT value FROM json_each(?))",
                (json.dumps(list(line.required_antigens)),),
            )
            for row in typed:
                negatives.setdefault(str(row["unit_id"]), set()).add(str(row["antigen"]))
        return tuple(
            CandidateUnit(
                unit_id=str(row["unit_id"]),
                component_type=line.component_type,
                blood_group=BloodGroup.parse(str(row["blood_group"])),
                expires_at=stored_datetime(str(row["expires_at"])),
                irradiated=row["irradiated_at"] is not None,
                washed=row["washed_at"] is not None,
                antigen_negative=frozenset(negatives.get(str(row["unit_id"]), set())),
            )
            for row in rows
        )

    # -- allocation -------------------------------------------------------

    def _next_allocation_id(self, line_id: str) -> str:
        count = self._store.scalar("SELECT COUNT(*) FROM allocations WHERE line_id = ?", (line_id,))
        sequence = int(count) + 1 if isinstance(count, int) else 1
        while self._store.exists(
            "SELECT 1 FROM allocations WHERE allocation_id = ?",
            (f"AL-{line_id}-{sequence}",),
        ):
            sequence += 1
        return f"AL-{line_id}-{sequence}"

    def allocate_order(
        self, order_id: str, *, actor: str, at: datetime | None = None
    ) -> AllocationOutcome:
        moment = at or utc_now()
        made: list[Allocation] = []
        shortages: list[LineShortage] = []
        with self._write(actor, at=moment) as allocator:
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
                    self._candidates(line, moment), line, quantity=needed, at=moment
                )
                for candidate in selection.chosen:
                    made.append(self._reserve(detail, line, candidate, allocator, moment))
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
        moment: datetime,
    ) -> Allocation:
        changed = self._store.execute(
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
            allocated_at=moment,
            reservation_expires_at=reservation_expiry(detail.order.urgency, moment),
            allocated_by=actor,
        )
        insert_record(self._store, "allocations", allocation)
        kind = "exact" if allocation.exact_group else "substitute"
        self._audit(
            actor,
            "allocation.reserve",
            "allocation",
            allocation.allocation_id,
            f"{candidate.unit_id} {candidate.blood_group.value} {kind} for {line.line_id}",
        )
        return allocation

    def get_allocation(self, allocation_id: str) -> Allocation:
        return get_record(
            self._store, "allocations", allocation_id, "allocation_not_found", Allocation
        )

    def list_allocations(
        self,
        *,
        order_id: str | None = None,
        status: AllocationStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[Allocation, ...]:
        candidates: list[tuple[str, object]] = [
            ("order_id = ?", order_id),
            ("status = ?", status.value if status else None),
        ]
        return page_records(
            self._store,
            "allocations",
            chosen(candidates),
            "allocated_at, allocation_id",
            (limit, offset),
            record_type=Allocation,
        )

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
        freed = self._store.execute(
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
        self._store.execute(
            "UPDATE allocations SET status = ?, released_at = ?, release_reason = ?"
            " WHERE allocation_id = ?",
            (target.value, format_datetime(at), reason, allocation.allocation_id),
        )
        self._audit(
            actor,
            f"allocation.{target.value}",
            "allocation",
            allocation.allocation_id,
            f"{allocation.unit_id} {reason}".strip(),
        )
        return self.get_allocation(allocation.allocation_id)

    def release_allocation(
        self, allocation_id: str, *, actor: str, reason: str, at: datetime | None = None
    ) -> Allocation:
        if not reason.strip():
            block("releasing a reservation requires a reason", "release_reason_required")
        moment = at or utc_now()
        with self._write(actor, at=moment) as releaser:
            allocation = self.get_allocation(allocation_id)
            if allocation.status is not AllocationStatus.RESERVED:
                block(
                    f"allocation {allocation_id} is {allocation.status.value}",
                    "allocation_not_reserved",
                )
            ended = self._end_reservation(
                allocation,
                AllocationStatus.RELEASED,
                actor=releaser,
                at=moment,
                reason=reason.strip(),
            )
            self._orders.refresh_status(allocation.order_id, actor=releaser)
        return ended

    def expire_reservations(
        self, *, actor: str, at: datetime | None = None
    ) -> tuple[Allocation, ...]:
        """Release every reservation whose window has lapsed."""
        moment = at or utc_now()
        ended: list[Allocation] = []
        with self._write(actor, at=moment) as sweeper:
            lapsed = page_records(
                self._store,
                "allocations",
                [
                    ("status = ?", AllocationStatus.RESERVED.value),
                    ("reservation_expires_at <= ?", format_datetime(moment)),
                ],
                "reservation_expires_at, allocation_id",
                (1000, 0),
                record_type=Allocation,
            )
            for allocation in lapsed:
                ended.append(
                    self._end_reservation(
                        allocation,
                        AllocationStatus.EXPIRED,
                        actor=sweeper,
                        at=moment,
                        reason="reservation window lapsed",
                    )
                )
            for order_id in sorted({allocation.order_id for allocation in ended}):
                self._orders.refresh_status(order_id, actor=sweeper)
        return tuple(ended)
