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
from datetime import date, datetime

from veinline.consumables import (
    MAX_LOT_QUANTITY,
    ConsumableItemType,
    LotStatus,
    LowStockLine,
    MovementKind,
    ParLevel,
    ReagentLot,
    StockMovement,
    assess_low_stock,
    plan_fefo_issue,
    status_after_movement,
    validate_lot,
    validate_movement,
    validate_par_level,
)
from veinline.failures import block, missing, reject
from veinline.repository import Repository
from veinline.validation import require_identifier, require_int_range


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

    def issue_to_session(
        self, item_type: ConsumableItemType, quantity: int, session_id: str, *,
        actor: str, at: datetime, reason: str = "",
    ) -> tuple[StockMovement, ...]:
        """Issue FEFO to a planned/open collection session.

        The whole issue is planned before anything moves, so a
        shortfall (including cover that only expired lots could
        provide) leaves every lot untouched.
        """
        session = require_identifier(session_id, "session_id")
        with self._write(actor, at) as issuer:
            row = self._query_one(
                "SELECT status FROM collection_sessions WHERE session_id = ?", (session,))
            if row is None:
                missing(f"session {session} is not recorded", "session_not_found")
            if str(row["status"]) not in ("planned", "open"):
                block(f"session {session} is {row['status']}; consumables issue only to a"
                      " planned or open session", "session_not_open_for_issue")
            lots = self.list_lots(item_type=item_type, limit=1000)
            plan = plan_fefo_issue(lots, quantity, at.date())
            return tuple(
                self._record_movement(issuer, lot, MovementKind.ISSUE, -take, reason=reason,
                                      session_id=session, at=at)
                for lot, take in plan)

    def waste_lot(
        self, lot_id: str, quantity: int, *, actor: str, at: datetime, reason: str,
    ) -> StockMovement:
        """Write stock off with a reason: torn, dropped, expired disposal."""
        wanted = require_int_range(quantity, "quantity", minimum=1, maximum=MAX_LOT_QUANTITY)
        _require_reason(reason, MovementKind.WASTE)
        with self._write(actor, at) as waster:
            lot = self.get_lot(lot_id)
            if wanted > lot.quantity:
                block(f"lot {lot_id} holds {lot.quantity}; cannot waste {wanted}",
                      "waste_exceeds_on_hand")
            return self._record_movement(waster, lot, MovementKind.WASTE, -wanted,
                                         reason=reason, session_id=None, at=at)

    def adjust_lot(
        self, lot_id: str, delta: int, *, actor: str, at: datetime, reason: str,
    ) -> StockMovement:
        """Stocktake correction, signed, never below zero on hand."""
        checked = require_int_range(delta, "quantity_delta", minimum=-MAX_LOT_QUANTITY,
                                    maximum=MAX_LOT_QUANTITY)
        _require_reason(reason, MovementKind.ADJUST)
        with self._write(actor, at) as adjuster:
            lot = self.get_lot(lot_id)
            if lot.quantity + checked < 0:
                block(f"lot {lot_id} holds {lot.quantity}; adjustment {checked:+d} would"
                      " take it below zero", "adjustment_below_zero")
            return self._record_movement(adjuster, lot, MovementKind.ADJUST, checked,
                                         reason=reason, session_id=None, at=at)

    def low_stock_report(self, on: date) -> tuple[LowStockLine, ...]:
        """Issuable stock against par per item type, as of ``on``.

        Quarantined and expired lots do not count as available: they
        cannot be issued, so counting them would hide the shortage
        the report exists to surface.
        """
        par_rows = self._query(
            "SELECT item_type, par_level FROM consumable_par_levels ORDER BY item_type")
        pars = tuple(ParLevel(ConsumableItemType.parse(str(row["item_type"])),
                              int(row["par_level"])) for row in par_rows)
        available_rows = self._query(
            "SELECT item_type, SUM(quantity) AS units FROM reagent_lots"
            " WHERE status = 'in_stock' AND expiry_date >= ? GROUP BY item_type",
            (on.isoformat(),))
        available = {ConsumableItemType.parse(str(row["item_type"])): int(row["units"])
                     for row in available_rows}
        return assess_low_stock(pars, available)


def _require_reason(reason: str, kind: MovementKind) -> None:
    """Refuse a blank waste/adjust reason before any state checks.

    Unusable input (exit 2) is reported ahead of a state conflict
    (exit 1), so the operator fixes the command before re-reading
    the stock position.
    """
    if not reason.strip():
        reject(f"a {kind.value} movement requires a reason", "movement_reason_required")
