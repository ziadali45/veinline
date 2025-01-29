"""Persistence for reagent lots and their stock movements.

The lot row carries the on-hand quantity for fast reads; the
movement ledger beside it is the reconciliation trail, written in
the same transaction as every quantity change and its audit row.
Issue is FEFO across issuable lots and refuses expired cover, so
short-dated stock is used first and dead stock is disposed of
through waste, never quietly issued to a session.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from veinline.consumables import (
    ConsumableItemType,
    LotStatus,
    MovementKind,
    ParLevel,
    ReagentLot,
    StockMovement,
    status_after_movement,
    validate_lot,
    validate_movement,
    validate_par_level,
)
from veinline.failures import block, reject
from veinline.repository import Repository


class ConsumableStore(Repository):
    """Reagent lots, movements, and par levels over a shared Store."""

    def receive_lot(
        self, lot: ReagentLot, *, actor: str, par_level: int | None = None, reason: str = "",
    ) -> ReagentLot:
        """Book a delivery in, optionally setting the item's par level.

        A lot arrives in stock or quarantined pending quality checks;
        an already-expired delivery is refused at the door rather
        than booked in to be wasted later.
        """
        checked = validate_lot(lot)
        if checked.status not in (LotStatus.IN_STOCK, LotStatus.QUARANTINED):
            block("a received lot starts in stock or quarantined", "lot_must_start_received")
        if checked.is_expired_on(checked.received_at.date()):
            reject("an expired lot cannot be received", "lot_expired_on_receipt")
        par = None if par_level is None else validate_par_level(
            ParLevel(checked.item_type, par_level))
        with self._write(actor, checked.received_at) as receiver:
            self._require_new("reagent_lots", checked.lot_id, "duplicate_lot")
            if self._exists(
                    "SELECT 1 FROM reagent_lots WHERE item_type = ? AND lot_number = ?",
                    (checked.item_type.value, checked.lot_number)):
                block(f"lot number {checked.lot_number} already held for "
                      f"{checked.item_type.value}", "duplicate_lot_number")
            self._insert("reagent_lots", checked)
            self._record_movement(receiver, checked, MovementKind.RECEIVE, checked.quantity,
                                  reason=reason, session_id=None, at=checked.received_at)
            if par is not None:
                self._execute(
                    "INSERT INTO consumable_par_levels (item_type, par_level) VALUES (?, ?)"
                    " ON CONFLICT (item_type) DO UPDATE SET par_level = excluded.par_level",
                    (par.item_type.value, par.par_level))
                self._audit(receiver, "consumable.par_set", "consumable_par_level",
                            par.item_type.value, f"par {par.par_level}")
        return self.get_lot(checked.lot_id)

    def get_lot(self, lot_id: str) -> ReagentLot:
        return self._get("reagent_lots", lot_id, "lot_not_found", ReagentLot)

    def list_lots(
        self, *, item_type: ConsumableItemType | None = None,
        status: LotStatus | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[ReagentLot, ...]:
        """Lots earliest-expiry first, the order FEFO would pick them."""
        filters: dict[str, object] = {"item_type": item_type, "status": status}
        return self._page("reagent_lots", filters, "expiry_date, lot_id", ReagentLot,
                          limit=limit, offset=offset)

    def movements_for(self, lot_id: str) -> tuple[StockMovement, ...]:
        self.get_lot(lot_id)
        return self._page("consumable_movements", {"lot_id": lot_id},
                          "occurred_at, movement_id", StockMovement, limit=1000)

    def _record_movement(
        self, actor: str, lot: ReagentLot, kind: MovementKind, delta: int, *,
        reason: str, session_id: str | None, at: datetime,
    ) -> StockMovement:
        """Ledger one quantity change, move the lot, and audit it.

        The caller has already decided the change is allowed; this
        is the single spelling of writing it, so the lot row, the
        movement, and the audit row can never drift apart.
        """
        movement = validate_movement(StockMovement(
            movement_id=f"MOV-{self._count('SELECT COUNT(*) FROM consumable_movements') + 1}",
            lot_id=lot.lot_id, kind=kind, quantity_delta=delta, reason=reason,
            session_id=session_id, occurred_at=at, actor=actor))
        # A received lot already carries its delivered quantity; the
        # other kinds move an existing lot from its on-hand figure.
        new_quantity = lot.quantity if kind is MovementKind.RECEIVE else lot.quantity + delta
        if kind is not MovementKind.RECEIVE:
            moved = validate_lot(replace(
                lot, quantity=new_quantity,
                status=status_after_movement(lot, new_quantity, at.date())))
            self._update("reagent_lots", lot.lot_id,
                         {"quantity": moved.quantity, "status": moved.status.value})
        self._insert("consumable_movements", movement)
        detail = f"{kind.value} {delta:+d} -> {new_quantity}"
        if session_id is not None:
            detail += f" for session {session_id}"
        if movement.reason:
            detail += f": {movement.reason}"
        self._audit_event(actor, f"reagent_lot.{kind.value}", lot.lot_id, detail)
        return movement
