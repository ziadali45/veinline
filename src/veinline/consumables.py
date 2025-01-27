"""Reagents and consumables: lots, movements, FEFO, par levels.

Antisera, screening kits, collection bags, and filters are stocked by
manufacturer lot. A lot is issuable only while it is in stock, holds
units, and has not passed its expiry date; issue picks lots
first-expiry-first-out so short-dated stock is used before it is
wasted. Every change to a lot's quantity is a movement with a reason,
so the on-hand figure can always be reconciled against the ledger.
Par levels are service policy per item type: how much issuable stock
should be on the shelf before somebody reorders.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime

from veinline.failures import block, reject
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    parse_enum,
    require_identifier,
    require_int_range,
    require_optional_identifier,
    require_text,
)

MAX_LOT_QUANTITY = 1_000_000
MAX_PAR_LEVEL = 1_000_000


class ConsumableItemType(ParseableEnum):
    ANTISERA = "antisera"
    SCREENING_KIT = "screening_kit"
    BAG = "bag"
    FILTER = "filter"
    OTHER = "other"

    @classmethod
    def parse(cls, text: str) -> ConsumableItemType:
        return parse_enum(cls, text, field="item_type")


class StorageBand(ParseableEnum):
    """The temperature band a lot must be kept in, per its label."""

    AMBIENT = "ambient"
    REFRIGERATED = "refrigerated"
    FROZEN = "frozen"


class LotStatus(ParseableEnum):
    IN_STOCK = "in_stock"
    QUARANTINED = "quarantined"
    EXHAUSTED = "exhausted"
    EXPIRED = "expired"

    @classmethod
    def parse(cls, text: str) -> LotStatus:
        return parse_enum(cls, text, field="lot_status")


@dataclass(frozen=True)
class ReagentLot:
    """One manufacturer lot of a consumable, with its on-hand count."""

    lot_id: str
    item_type: ConsumableItemType
    lot_number: str
    expiry_date: date
    quantity: int
    storage_band: StorageBand
    received_at: datetime
    status: LotStatus = LotStatus.IN_STOCK

    def is_expired_on(self, on: date) -> bool:
        """Past expiry on ``on``; the expiry date itself is usable."""
        return self.expiry_date < on

    def effective_status(self, on: date) -> LotStatus:
        """Status as of ``on``, ageing in-stock lots past expiry.

        The stored status only moves when a movement touches the lot,
        so a lot that quietly passes its expiry date still says
        ``in_stock`` until then; readers asking "as of today" get the
        honest answer from here instead.
        """
        if self.status is LotStatus.IN_STOCK and self.is_expired_on(on):
            return LotStatus.EXPIRED
        return self.status

    def issuable_on(self, on: date) -> bool:
        return self.effective_status(on) is LotStatus.IN_STOCK and self.quantity > 0


def validate_lot(lot: ReagentLot) -> ReagentLot:
    """Return a normalised lot, refusing inconsistent state."""
    require_aware(lot.received_at, message="received_at must carry a timezone")
    quantity = require_int_range(lot.quantity, "quantity", minimum=0, maximum=MAX_LOT_QUANTITY)
    # Exhausted is exactly "nothing left": a lot holding units is not
    # exhausted, and an empty lot is never still in stock, held, or
    # awaiting disposal as expired.
    if (quantity == 0) is not (lot.status is LotStatus.EXHAUSTED):
        reject("only an exhausted lot holds zero quantity", "lot_quantity_status_mismatch")
    return replace(lot,
        lot_id=require_identifier(lot.lot_id, "lot_id"),
        lot_number=require_text(lot.lot_number, "lot_number"),
        quantity=quantity)


class MovementKind(ParseableEnum):
    RECEIVE = "receive"
    ISSUE = "issue"
    WASTE = "waste"
    ADJUST = "adjust"

    @classmethod
    def parse(cls, text: str) -> MovementKind:
        return parse_enum(cls, text, field="movement_kind")


@dataclass(frozen=True)
class StockMovement:
    """One signed change to a lot's quantity, with its reason."""

    movement_id: str
    lot_id: str
    kind: MovementKind
    quantity_delta: int
    reason: str
    session_id: str | None
    occurred_at: datetime
    actor: str


# Receive only adds, issue and waste only take away; an adjustment is
# a stocktake correction and may go either way, but never nowhere.
_MOVEMENT_SIGNS: dict[MovementKind, int] = {
    MovementKind.RECEIVE: 1, MovementKind.ISSUE: -1, MovementKind.WASTE: -1,
}


def validate_movement(movement: StockMovement) -> StockMovement:
    """Return a normalised movement, refusing sign/session misuse."""
    require_aware(movement.occurred_at, message="occurred_at must carry a timezone")
    delta = movement.quantity_delta
    if delta == 0:
        reject("a stock movement must change the quantity", "zero_stock_movement")
    sign = _MOVEMENT_SIGNS.get(movement.kind)
    if sign is not None and (delta > 0) is not (sign > 0):
        reject(f"a {movement.kind.value} movement cannot move quantity that way",
               "movement_sign_mismatch")
    if movement.kind is MovementKind.ISSUE and movement.session_id is None:
        reject("an issue names the session it supplies", "issue_session_required")
    if movement.kind is not MovementKind.ISSUE and movement.session_id is not None:
        reject("only an issue movement names a session", "session_on_non_issue_movement")
    # Waste and adjustments are where stock quietly disappears, so
    # those two always carry a written reason; a delivery or a
    # session issue explains itself through its own reference.
    reason = movement.reason.strip()
    if movement.kind in (MovementKind.WASTE, MovementKind.ADJUST) and not reason:
        reject(f"a {movement.kind.value} movement requires a reason",
               "movement_reason_required")
    return replace(movement,
        movement_id=require_identifier(movement.movement_id, "movement_id"),
        lot_id=require_identifier(movement.lot_id, "lot_id"),
        reason=reason,
        session_id=require_optional_identifier(movement.session_id, "session_id"),
        actor=require_text(movement.actor, "actor"))


def fefo_order(lots: tuple[ReagentLot, ...], on: date) -> tuple[ReagentLot, ...]:
    """Issuable lots earliest-expiry first; lot id breaks ties."""
    issuable = [lot for lot in lots if lot.issuable_on(on)]
    return tuple(sorted(issuable, key=lambda lot: (lot.expiry_date, lot.lot_id)))


def plan_fefo_issue(
    lots: tuple[ReagentLot, ...], quantity: int, on: date,
) -> tuple[tuple[ReagentLot, int], ...]:
    """Split an issue across issuable lots, earliest expiry first.

    Refuses rather than part-filling: a session either gets what it
    asked for or a stable code saying why not. When expired stock
    would have covered the shortfall the code says so, because
    "order more" and "dispose of the expired lot first" are
    different instructions to the operator.
    """
    wanted = require_int_range(quantity, "quantity", minimum=1, maximum=MAX_LOT_QUANTITY)
    ordered = fefo_order(lots, on)
    issuable_total = sum(lot.quantity for lot in ordered)
    if issuable_total < wanted:
        expired_total = sum(lot.quantity for lot in lots
                            if lot.effective_status(on) is LotStatus.EXPIRED)
        if issuable_total + expired_total >= wanted:
            block("only expired lots could cover this issue; expired stock cannot issue",
                  "expired_lot_cannot_issue")
        block(f"only {issuable_total} issuable, {wanted} requested",
              "insufficient_consumable_stock")
    plan: list[tuple[ReagentLot, int]] = []
    remaining = wanted
    for lot in ordered:
        if remaining == 0:
            break
        take = min(lot.quantity, remaining)
        plan.append((lot, take))
        remaining -= take
    return tuple(plan)


def status_after_movement(lot: ReagentLot, new_quantity: int, on: date) -> LotStatus:
    """Stored status once a movement leaves ``new_quantity`` on hand.

    Empty is exhausted whatever it was; a quarantined lot stays held
    until quality releases it (no movement here releases a hold);
    anything else past its expiry date is expired, the rest in stock.
    """
    if new_quantity == 0:
        return LotStatus.EXHAUSTED
    if lot.status is LotStatus.QUARANTINED:
        return LotStatus.QUARANTINED
    if lot.is_expired_on(on):
        return LotStatus.EXPIRED
    return LotStatus.IN_STOCK


@dataclass(frozen=True)
class ParLevel:
    """Reorder policy for one item type: issuable units to hold."""

    item_type: ConsumableItemType
    par_level: int


def validate_par_level(par: ParLevel) -> ParLevel:
    checked = require_int_range(par.par_level, "par_level", minimum=0, maximum=MAX_PAR_LEVEL)
    return replace(par, par_level=checked)


@dataclass(frozen=True)
class LowStockLine:
    item_type: ConsumableItemType
    par_level: int
    available: int

    @property
    def deficit(self) -> int:
        return max(0, self.par_level - self.available)

    @property
    def is_low(self) -> bool:
        return self.deficit > 0


def assess_low_stock(
    par_levels: tuple[ParLevel, ...], available: dict[ConsumableItemType, int],
) -> tuple[LowStockLine, ...]:
    """Compare issuable counts against par, one line per policy.

    Only item types with a par level are assessed: an unmanaged item
    is not automatically low. Lines sort by item type so the report
    is stable between runs.
    """
    lines = [LowStockLine(par.item_type, par.par_level, available.get(par.item_type, 0))
             for par in par_levels]
    return tuple(sorted(lines, key=lambda line: line.item_type.value))
