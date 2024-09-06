"""Persistence for hospital orders and their lines.

Intake is one transaction: the order, every line, and the audit row
land together or not at all, so a half-written order can never be
allocated against. Status is refreshed from fulfilment counts after
every allocation/issue change through ``refresh_status``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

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
from veinline.repository import (
    Repository,
    chosen,
    get_record,
    insert_record,
    page_records,
    require_new,
)
from veinline.store import Store
from veinline.timeutil import format_datetime, utc_now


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
        if not lines:
            return ()
        # One grouped query for every line: reserved allocations are
        # coverage held, issued allocations are coverage delivered.
        rows = self._store.query(
            "SELECT line_id,"
            " SUM(CASE WHEN status = 'reserved' THEN 1 ELSE 0 END) AS reserved,"
            " SUM(CASE WHEN status = 'issued' THEN 1 ELSE 0 END) AS issued"
            " FROM allocations WHERE order_id = ? GROUP BY line_id",
            (lines[0].order_id,),
        )
        counts = {
            str(row["line_id"]): (int(row["reserved"] or 0), int(row["issued"] or 0))
            for row in rows
        }
        return tuple(
            LineProgress(line.line_id, line.quantity, *counts.get(line.line_id, (0, 0)))
            for line in lines
        )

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

    def cancel_order(
        self, order_id: str, *, actor: str, reason: str, at: datetime | None = None
    ) -> OrderDetail:
        """Cancel and return every reserved unit to available stock."""
        if not reason.strip():
            block("cancelling an order requires a reason", "cancel_reason_required")
        moment = at or utc_now()
        with self._write(actor, at=moment) as canceller:
            detail = self.get_order(order_id)
            refusal = order_cancel_refusal(detail.order.status, detail.progress)
            if refusal is not None:
                block(f"order {order_id} cannot be cancelled", refusal)
            held = self._store.query(
                "SELECT allocation_id, unit_id FROM allocations"
                " WHERE order_id = ? AND status = 'reserved'",
                (order_id,),
            )
            for row in held:
                self._store.execute(
                    "UPDATE component_units SET status = 'available'"
                    " WHERE unit_id = ? AND status = 'reserved'",
                    (str(row["unit_id"]),),
                )
                self._store.execute(
                    "UPDATE allocations SET status = 'cancelled', released_at = ?,"
                    " release_reason = ? WHERE allocation_id = ?",
                    (format_datetime(moment), reason.strip(), str(row["allocation_id"])),
                )
            self._store.execute(
                "UPDATE hospital_orders SET status = 'cancelled' WHERE order_id = ?",
                (order_id,),
            )
            detail_text = f"{reason.strip()} ({len(held)} reservations released)"
            self._audit(canceller, "order.cancel", "hospital_order", order_id, detail_text)
        return self.get_order(order_id)
