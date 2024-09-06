"""Persistence for crossmatches against reserved allocations.

A serological crossmatch is recorded against the allocation it tests,
so unit and patient identity come from the reservation, never from
free-typed input that could drift from it. An incompatible result
ends the reservation in the same transaction: the unit goes back to
stock for other patients and the line reopens for re-allocation.
Electronic issue is computed from recorded facts, not recorded by
hand, so an ineligible electronic issue cannot be written into
existence.
"""

from __future__ import annotations

from datetime import datetime

from veinline.allocation import Allocation, AllocationStatus
from veinline.allocation_store import AllocationStore
from veinline.blood import compatible
from veinline.component_records import fetch_unit
from veinline.components import ComponentUnit
from veinline.crossmatch import (
    CrossmatchMethod,
    CrossmatchRecord,
    CrossmatchResult,
    ElectronicIssueFacts,
    crossmatch_expiry,
    crossmatch_refusal,
    electronic_issue_refusal,
    requires_crossmatch,
    validate_crossmatch,
)
from veinline.failures import block
from veinline.order_store import OrderStore
from veinline.orders import OrderLine
from veinline.repository import Repository, get_record, insert_record, page_records, require_new
from veinline.store import Store
from veinline.timeutil import utc_now


class CrossmatchStore(Repository):
    """Crossmatches over a shared store."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._allocations = AllocationStore(store)
        self._orders = OrderStore(store)

    def _reserved_allocation(self, allocation_id: str) -> tuple[Allocation, OrderLine]:
        allocation = self._allocations.get_allocation(allocation_id)
        if allocation.status is not AllocationStatus.RESERVED:
            block(
                f"allocation {allocation_id} is {allocation.status.value}, not reserved",
                "allocation_not_reserved",
            )
        return allocation, self._orders.get_line(allocation.line_id)

    def _next_crossmatch_id(self, allocation_id: str) -> str:
        count = self._store.scalar(
            "SELECT COUNT(*) FROM crossmatches WHERE allocation_id = ?", (allocation_id,)
        )
        sequence = int(count) + 1 if isinstance(count, int) else 1
        return f"XM-{allocation_id}-{sequence}"

    def record_crossmatch(
        self,
        allocation_id: str,
        *,
        result: CrossmatchResult,
        performed_at: datetime,
        performed_by: str,
        actor: str,
        notes: str = "",
        crossmatch_id: str | None = None,
        now: datetime | None = None,
    ) -> CrossmatchRecord:
        """Record a serological crossmatch for a reserved unit."""
        with self._write(actor, at=performed_at) as recorder:
            allocation, line = self._reserved_allocation(allocation_id)
            if not requires_crossmatch(line.component_type):
                block(
                    f"{line.component_type.value} is issued on group compatibility,"
                    " not crossmatched",
                    "crossmatch_not_applicable",
                )
            record = validate_crossmatch(
                CrossmatchRecord(
                    crossmatch_id=crossmatch_id or self._next_crossmatch_id(allocation_id),
                    allocation_id=allocation_id,
                    unit_id=allocation.unit_id,
                    patient_ref=line.patient_ref,
                    method=CrossmatchMethod.SEROLOGICAL,
                    result=result,
                    performed_at=performed_at,
                    expires_at=crossmatch_expiry(performed_at),
                    performed_by=performed_by,
                    notes=notes,
                ),
                now=now or utc_now(),
            )
            require_new(self._store, "crossmatches", record.crossmatch_id, "duplicate_crossmatch")
            insert_record(self._store, "crossmatches", record)
            self._audit(
                recorder,
                "crossmatch.record",
                "crossmatch",
                record.crossmatch_id,
                f"{record.unit_id} for {record.patient_ref}: {result.value}",
            )
            if result is CrossmatchResult.INCOMPATIBLE:
                self._allocations.release_allocation(
                    allocation_id,
                    actor=recorder,
                    reason="crossmatch incompatible",
                    at=performed_at,
                )
        return self.get_crossmatch(record.crossmatch_id)

    def electronic_issue(
        self, allocation_id: str, *, actor: str, at: datetime | None = None
    ) -> CrossmatchRecord:
        """Compute and record an electronic-issue decision."""
        moment = at or utc_now()
        with self._write(actor, at=moment) as decider:
            allocation, line = self._reserved_allocation(allocation_id)
            unit = fetch_unit(self._store, allocation.unit_id)
            refusal = electronic_issue_refusal(
                ElectronicIssueFacts(
                    component_type=line.component_type,
                    unit_group=unit.blood_group,
                    patient_group=line.patient_group,
                    antibody_screen_negative=line.antibody_screen_negative,
                    patient_group_confirmed=line.patient_group_confirmed,
                    unit_expires_at=unit.expires_at,
                ),
                at=moment,
            )
            if refusal is not None:
                block(f"electronic issue refused for {allocation.unit_id}", refusal)
            record = validate_crossmatch(
                CrossmatchRecord(
                    crossmatch_id=self._next_crossmatch_id(allocation_id),
                    allocation_id=allocation_id,
                    unit_id=allocation.unit_id,
                    patient_ref=line.patient_ref,
                    method=CrossmatchMethod.ELECTRONIC,
                    result=CrossmatchResult.COMPATIBLE,
                    performed_at=moment,
                    expires_at=crossmatch_expiry(moment),
                    performed_by=decider,
                ),
                now=moment,
            )
            insert_record(self._store, "crossmatches", record)
            self._audit(
                decider,
                "crossmatch.electronic_issue",
                "crossmatch",
                record.crossmatch_id,
                f"{record.unit_id} for {record.patient_ref}",
            )
        return record

    def get_crossmatch(self, crossmatch_id: str) -> CrossmatchRecord:
        return get_record(
            self._store, "crossmatches", crossmatch_id, "crossmatch_not_found", CrossmatchRecord
        )

    def list_crossmatches(self, allocation_id: str) -> tuple[CrossmatchRecord, ...]:
        self._allocations.get_allocation(allocation_id)
        return page_records(
            self._store,
            "crossmatches",
            [("allocation_id = ?", allocation_id)],
            "performed_at, crossmatch_id",
            (1000, 0),
            record_type=CrossmatchRecord,
        )

    def latest_crossmatch(self, allocation_id: str) -> CrossmatchRecord | None:
        records = self.list_crossmatches(allocation_id)
        return records[-1] if records else None

    def issue_refusal(
        self, allocation: Allocation, line: OrderLine, unit: ComponentUnit, *, at: datetime
    ) -> str | None:
        """Why this allocation cannot be issued now, or None.

        The latest crossmatch decides: an earlier compatible result
        does not override a later incompatible or inconclusive one.
        Components that are not crossmatched still need group
        compatibility and shelf life at the issue instant.
        """
        if unit.expires_at <= at:
            return "component_expired"
        if not compatible(unit.blood_group, line.patient_group, line.component_type):
            return "group_incompatible"
        if not requires_crossmatch(line.component_type):
            return None
        latest = self.latest_crossmatch(allocation.allocation_id)
        if latest is None:
            return "crossmatch_required"
        return crossmatch_refusal(latest, patient_ref=line.patient_ref, unit_id=unit.unit_id, at=at)
