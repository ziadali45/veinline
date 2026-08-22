"""Persistence for component modification orders.

The order row is the prescription; the unit row is only touched at
completion, in the same transaction as the order's completion and
its audit rows. Aliquoting writes each child twice over -- a
``modification_aliquots`` record tying it to the order and a real
component unit inheriting the parent's group, donation, location,
and processing stamps -- then moves the parent to ``split`` so it
can never be issued alongside its children. One open order per
unit: a second prescription against a unit already being modified
is refused, not queued silently. Every write audits; list and
summary reads are single bound-parameter queries, never per-row.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline import modification as md
from veinline.component_records import ComponentRepository
from veinline.components import ComponentStatus
from veinline.failures import block
from veinline.records import render_values
from veinline.timeutil import format_datetime


@dataclass(frozen=True)
class ModificationSummary:
    """Order counts by status and type, plus aliquot totals."""

    by_status: dict[str, int]
    by_type: dict[str, int]
    open_orders: int
    overdue_open: int
    aliquots: int
    aliquot_volume_ml: int
    residual_ml: int


class ModificationStore(ComponentRepository):
    """Modification orders and aliquot children over a shared store."""

    def request(self, order: md.ModificationOrder, *, at: datetime,
                actor: str) -> md.ModificationOrder:
        with self._write(actor, at) as recorder:
            if recorder != order.requested_by.strip():
                block("the recording actor must be the requester",
                      "modification_requester_mismatch")
            unit = self._fetch(order.unit_id.strip())
            checked = md.validate_request(replace(order, actor=recorder), unit)
            self._require_new("modification_orders", checked.order_id,
                              "duplicate_modification_order")
            if self._exists(
                    "SELECT 1 FROM modification_orders WHERE unit_id = ?"
                    " AND status IN ('requested', 'approved', 'in_progress')",
                    (checked.unit_id,)):
                block(f"unit {checked.unit_id} already has an open "
                      "modification order", "modification_order_already_open")
            self._insert("modification_orders", checked)
            self._audit_event(
                recorder, "modification.request", checked.order_id,
                f"{checked.modification_type.value} unit {checked.unit_id}"
                f" {checked.component_type.value}"
                f" expiry {format_datetime(checked.original_expires_at)}")
        return checked

    def get(self, order_id: str) -> md.ModificationOrder:
        return self._get("modification_orders", order_id.strip(),
                         "modification_order_not_found", md.ModificationOrder)

    def list_orders(self, *, status: md.OrderStatus | None = None,
                    modification_type: md.ModificationType | None = None,
                    unit_id: str | None = None, limit: int = 100,
                    offset: int = 0) -> tuple[md.ModificationOrder, ...]:
        return self._page(
            "modification_orders",
            {"status": status, "modification_type": modification_type,
             "unit_id": unit_id.strip() if unit_id else None},
            "requested_at, order_id", md.ModificationOrder,
            limit=limit, offset=offset)

    def aliquots(self, order_id: str) -> tuple[md.AliquotChild, ...]:
        self.get(order_id)
        return self._rows_for(md.AliquotChild, "modification_aliquots", "order_id",
                              order_id.strip(), "sequence")

    def standing(self, order_id: str, *, at: datetime) -> md.OrderStanding:
        return md.standing(self.get(order_id), at=at)

    def _transition(self, order_id: str, moved: md.ModificationOrder,
                    action: str, detail: str) -> md.ModificationOrder:
        values = render_values(moved, storage=True)
        changes = {key: values[key] for key in (
            "status", "decision_by", "decision_at", "decision_reason",
            "started_by", "started_at", "completed_by", "completed_at",
            "modified_expires_at", "residual_leukocytes", "residual_ml",
            "actor")}
        self._update("modification_orders", order_id, changes)
        self._audit_event(moved.actor, action, order_id, detail)
        return moved

    def _decide(self, order_id: str, verb: str, *, actor: str, at: datetime,
                reason: str = "") -> md.ModificationOrder:
        """One decision verb: load, move in the domain, store, audit."""
        with self._write(actor, at):
            order = self.get(order_id)
            if verb == "approve":
                moved = md.approve(order, actor=actor, at=at)
                detail = f"requested by {order.requested_by}"
            elif verb == "start":
                unit = self._fetch(order.unit_id)
                unit.ensure_live("modification_unit_not_live")
                moved = md.start(order, actor=actor, at=at)
                detail = f"unit {order.unit_id}"
            elif verb == "reject":
                moved = md.reject_order(order, actor=actor, at=at, reason=reason)
                detail = moved.decision_reason
            else:
                moved = md.cancel(order, actor=actor, at=at, reason=reason)
                detail = moved.decision_reason
            return self._transition(order.order_id, moved,
                                    f"modification.{verb}", detail)

    def approve(self, order_id: str, *, actor: str, at: datetime) -> md.ModificationOrder:
        return self._decide(order_id, "approve", actor=actor, at=at)

    def reject(self, order_id: str, *, actor: str, at: datetime,
               reason: str) -> md.ModificationOrder:
        return self._decide(order_id, "reject", actor=actor, at=at, reason=reason)

    def cancel(self, order_id: str, *, actor: str, at: datetime,
               reason: str) -> md.ModificationOrder:
        return self._decide(order_id, "cancel", actor=actor, at=at, reason=reason)

    def start(self, order_id: str, *, actor: str, at: datetime) -> md.ModificationOrder:
        return self._decide(order_id, "start", actor=actor, at=at)

    def complete(self, order_id: str, *, actor: str, at: datetime,
                 residual_leukocytes: int = 0) -> md.ModificationOrder:
        with self._write(actor, at):
            order = self.get(order_id)
            unit = self._fetch(order.unit_id)
            if (unit.volume_ml != order.parent_volume_ml
                    or unit.expires_at != order.original_expires_at):
                block("the unit changed since the order was requested",
                      "modification_unit_changed")
            unit.ensure_live("modification_unit_not_live")
            moved = md.complete(order, actor=actor, at=at,
                                residual_leukocytes=residual_leukocytes)
            expiry = moved.modified_expires_at or order.original_expires_at
            if moved.modification_type is md.ModificationType.ALIQUOTING:
                self._complete_aliquoting(moved, unit_status=unit.status,
                                          at=at)
            else:
                self._apply_to_unit(moved, expiry=expiry, at=at)
            detail = (f"{moved.modification_type.value} unit {order.unit_id}"
                      f" expiry {format_datetime(expiry)}")
            if moved.residual_ml is not None:
                detail += f" residual {moved.residual_ml}ml"
            done = self._transition(order.order_id, moved,
                                    "modification.complete", detail)
            self._audit_unit(moved.actor, "modification.applied",
                             order.unit_id, detail)
            return done

    def _apply_to_unit(self, order: md.ModificationOrder, *,
                       expiry: datetime, at: datetime) -> None:
        changes: dict[str, object] = {"expires_at": format_datetime(expiry)}
        if order.modification_type is md.ModificationType.VOLUME_REDUCTION:
            changes["volume_ml"] = order.target_volume_ml
        if order.modification_type is md.ModificationType.IRRADIATION:
            changes["irradiated_at"] = format_datetime(at)
        if order.modification_type is md.ModificationType.WASHING:
            changes["washed_at"] = format_datetime(at)
        self._update("component_units", order.unit_id, changes)

    def _complete_aliquoting(self, order: md.ModificationOrder, *,
                             unit_status: ComponentStatus,
                             at: datetime) -> None:
        parent = self._fetch(order.unit_id)
        for child in md.aliquot_children(order):
            self._require_new("modification_aliquots", child.aliquot_id,
                              "duplicate_modification_aliquot")
            self._insert("modification_aliquots", child)
            unit = replace(parent, unit_id=child.aliquot_id,
                           parent_unit_id=parent.unit_id, status=unit_status,
                           volume_ml=child.volume_ml, expires_at=child.expires_at,
                           created_at=at, discard_reason=None,
                           notes=f"aliquot of {parent.unit_id} by {order.order_id}")
            self._checked_id(child.aliquot_id)
            self._insert_unit(unit)
            self._link(child.aliquot_id, parent.unit_id, "aliquot")
            self._audit_unit(order.actor, "modification.aliquot_child",
                             child.aliquot_id,
                             f"{child.volume_ml}ml from {parent.unit_id}")
        self._move(parent, ComponentStatus.SPLIT)

    def summary(self, *, at: datetime) -> ModificationSummary:
        by_status = {str(row["status"]): int(row["n"]) for row in self._query(
            "SELECT status, COUNT(*) AS n FROM modification_orders"
            " GROUP BY status")}
        by_type = {str(row["modification_type"]): int(row["n"])
                   for row in self._query(
                       "SELECT modification_type, COUNT(*) AS n"
                       " FROM modification_orders GROUP BY modification_type")}
        aliquot_count = self._count(
            "SELECT COUNT(*) FROM modification_aliquots")
        aliquot_volume = self._count(
            "SELECT COALESCE(SUM(volume_ml), 0) FROM modification_aliquots")
        residual_total = self._count(
            "SELECT COALESCE(SUM(residual_ml), 0) FROM modification_orders"
            " WHERE status = 'completed'")
        overdue = self._count(
            "SELECT COUNT(*) FROM modification_orders"
            " WHERE status IN ('requested', 'approved', 'in_progress')"
            " AND original_expires_at <= ?", (format_datetime(at),))
        return ModificationSummary(
            by_status=by_status, by_type=by_type,
            open_orders=sum(by_status.get(status.value, 0)
                            for status in md.OrderStatus if status.is_open),
            overdue_open=overdue, aliquots=aliquot_count,
            aliquot_volume_ml=aliquot_volume, residual_ml=residual_total)
