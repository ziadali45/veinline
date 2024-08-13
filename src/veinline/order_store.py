"""Persistence for hospital orders and their lines.

Intake is one transaction: the order, every line, and the audit row
land together or not at all, so a half-written order can never be
allocated against. Status is refreshed from fulfilment counts after
every allocation/issue change through ``refresh_status``.
"""

from __future__ import annotations

from dataclasses import dataclass

from veinline.failures import block
from veinline.hospital_store import HospitalStore
from veinline.orders import (
    HospitalOrder,
    LineProgress,
    OrderLine,
    OrderStatus,
    Urgency,
    derive_order_status,
    order_cancel_refusal,
    validate_order,
)
from veinline.repository import chosen, get_record, insert_record, page_records, require_new
from veinline.store import Repository, Store


@dataclass(frozen=True)
class OrderDetail:
    order: HospitalOrder
    lines: tuple[OrderLine, ...]
    progress: tuple[LineProgress, ...]

    def progress_for(self, line_id: str) -> LineProgress:
        for entry in self.progress:
            if entry.line_id == line_id:
                return entry
        raise KeyError(line_id)


class OrderStore(Repository):
    """Orders over a shared store, composing the hospital guard."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._hospitals = HospitalStore(store)

    def place_order(
        self, order: HospitalOrder, lines: tuple[OrderLine, ...], *, actor: str
    ) -> OrderDetail:
        checked_order, checked_lines = validate_order(order, lines)
        with self._write(actor, at=checked_order.placed_at) as placer:
            self._hospitals.require_ordering_hospital(checked_order.hospital_id)
            require_new(self._store, "hospital_orders", checked_order.order_id, "duplicate_order")
            for line in checked_lines:
                require_new(self._store, "order_lines", line.line_id, "duplicate_order_line")
            insert_record(self._store, "hospital_orders", checked_order)
            for line in checked_lines:
                insert_record(self._store, "order_lines", line)
            units = sum(line.quantity for line in checked_lines)
            detail = f"{checked_order.urgency.value} {len(checked_lines)} lines {units} units"
            self._audit(placer, "order.place", "hospital_order", checked_order.order_id, detail)
        return self.get_order(checked_order.order_id)

    def get_order(self, order_id: str) -> OrderDetail:
        order = get_record(
            self._store, "hospital_orders", order_id, "order_not_found", HospitalOrder
        )
        lines = page_records(
            self._store,
            "order_lines",
            [("order_id = ?", order_id)],
            "line_id",
            (1000, 0),
            record_type=OrderLine,
        )
        return OrderDetail(order=order, lines=lines, progress=self._progress(lines))

    def get_line(self, line_id: str) -> OrderLine:
        return get_record(self._store, "order_lines", line_id, "order_line_not_found", OrderLine)

    def _progress(self, lines: tuple[OrderLine, ...]) -> tuple[LineProgress, ...]:
        # Allocation/issue tables arrive with the allocation schema;
        # until then every line is honestly unfulfilled. The query that
        # replaces this counts active reservations and issued units.
        return tuple(LineProgress(line.line_id, line.quantity, 0, 0) for line in lines)

    def list_orders(
        self,
        *,
        hospital_id: str | None = None,
        status: OrderStatus | None = None,
        urgency: Urgency | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[HospitalOrder, ...]:
        if hospital_id is not None:
            self._hospitals.get_hospital(hospital_id)
        candidates: list[tuple[str, object]] = [
            ("hospital_id = ?", hospital_id),
            ("status = ?", status.value if status else None),
            ("urgency = ?", urgency.value if urgency else None),
        ]
        return page_records(
            self._store,
            "hospital_orders",
            chosen(candidates),
            "required_by, order_id",
            (limit, offset),
            record_type=HospitalOrder,
        )

    def refresh_status(self, order_id: str, *, actor: str) -> OrderDetail:
        """Re-derive and persist status from current fulfilment counts."""
        with self._write(actor) as refresher:
            detail = self.get_order(order_id)
            derived = derive_order_status(detail.order.status, detail.progress)
            if derived is not detail.order.status:
                self._store.execute(
                    "UPDATE hospital_orders SET status = ? WHERE order_id = ?",
                    (derived.value, order_id),
                )
                change = f"{detail.order.status.value}->{derived.value}"
                self._audit(refresher, "order.status", "hospital_order", order_id, change)
        return self.get_order(order_id)

    def cancel_order(self, order_id: str, *, actor: str, reason: str) -> OrderDetail:
        if not reason.strip():
            block("cancelling an order requires a reason", "cancel_reason_required")
        with self._write(actor) as canceller:
            detail = self.get_order(order_id)
            refusal = order_cancel_refusal(detail.order.status, detail.progress)
            if refusal is not None:
                block(f"order {order_id} cannot be cancelled", refusal)
            self._store.execute(
                "UPDATE hospital_orders SET status = 'cancelled' WHERE order_id = ?",
                (order_id,),
            )
            self._audit(canceller, "order.cancel", "hospital_order", order_id, reason.strip())
        return self.get_order(order_id)
