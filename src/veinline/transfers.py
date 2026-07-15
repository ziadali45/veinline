"""Inter-site transfer receipt and balancing suggestions.

Request, unit, and picking records live in
veinline.transfer_records and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from itertools import groupby

from veinline.blood import BloodGroup, ComponentType
from veinline.failures import block, reject
from veinline.timeutil import require_all_aware
from veinline.transfer_records import (
    DEFAULT_MIN_SHELF_HOURS,
    MAX_MIN_SHELF_HOURS,
    MAX_SITE_TARGET_UNITS,
    MAX_TRANSFER_QUANTITY,
    SiteStockTarget,
    TransferRequest,
    TransferStatus,
    TransferUnit,
    TransferUnitOutcome,
    select_transfer_units,
    transfer_transition_refusal,
    validate_site_target,
    validate_transfer_request,
)

__all__ = [
    "DEFAULT_MIN_SHELF_HOURS",
    "MAX_MIN_SHELF_HOURS",
    "MAX_SITE_TARGET_UNITS",
    "MAX_TRANSFER_QUANTITY",
    "ReceiptReconciliation",
    "SiteStockCell",
    "SiteStockTarget",
    "TransferRequest",
    "TransferStatus",
    "TransferSuggestion",
    "TransferUnit",
    "TransferUnitOutcome",
    "reconcile_receipt",
    "require_receipt_moments",
    "select_transfer_units",
    "suggest_transfers",
    "transfer_transition_refusal",
    "validate_site_target",
    "validate_transfer_request",
]

@dataclass(frozen=True)
class ReceiptReconciliation:
    """Every picked unit accounted for, in picked order per outcome."""

    received: tuple[str, ...]
    damaged: tuple[str, ...]
    short: tuple[str, ...]

    @property
    def status(self) -> TransferStatus:
        if self.damaged or self.short:
            return TransferStatus.SHORT_RECEIVED
        return TransferStatus.RECEIVED

    @property
    def is_complete(self) -> bool:
        return self.status is TransferStatus.RECEIVED


def reconcile_receipt(
    picked_ids: tuple[str, ...], *, received: tuple[str, ...], damaged: tuple[str, ...],
    short: tuple[str, ...],
) -> ReceiptReconciliation:
    """Account for every picked unit exactly once, or refuse.

    The receiving operator names each outcome explicitly; a unit in
    no list is unaccounted stock, not an implied shortage, and a unit
    in two lists is a contradictory record. Both refuse the receipt
    so the discrepancy is resolved at the bench, not in the audit.
    """
    outcomes = {"received": received, "damaged": damaged, "short": short}
    for name, unit_ids in outcomes.items():
        if len(set(unit_ids)) != len(unit_ids):
            reject(f"a unit is listed twice as {name}", "duplicate_receipt_unit")
    picked = set(picked_ids)
    named = [unit_id for unit_ids in outcomes.values() for unit_id in unit_ids]
    foreign = sorted(set(named) - picked)
    if foreign:
        block(f"units not picked for this transfer: {', '.join(foreign)}",
              "unit_not_on_transfer")
    if len(set(named)) != len(named):
        reject("a unit has two receipt outcomes", "conflicting_receipt_outcome")
    unaccounted = [unit_id for unit_id in picked_ids if unit_id not in set(named)]
    if unaccounted:
        block(f"receipt does not account for: {', '.join(unaccounted)}", "receipt_incomplete")
    by_outcome = {name: set(unit_ids) for name, unit_ids in outcomes.items()}
    ordered = {name: tuple(unit_id for unit_id in picked_ids if unit_id in members)
               for name, members in by_outcome.items()}
    return ReceiptReconciliation(received=ordered["received"], damaged=ordered["damaged"],
                                 short=ordered["short"])


@dataclass(frozen=True)
class SiteStockCell:
    """One site's issuable count against its target for one cell."""

    site_target: SiteStockTarget
    available: int

    @property
    def location_id(self) -> str:
        return self.site_target.location_id

    @property
    def component_type(self) -> ComponentType:
        return self.site_target.component_type

    @property
    def blood_group(self) -> BloodGroup:
        return self.site_target.blood_group

    @property
    def target(self) -> int:
        return self.site_target.target_units

    @property
    def shortage(self) -> int:
        return max(0, self.target - self.available)

    @property
    def surplus(self) -> int:
        return max(0, self.available - self.target)


@dataclass(frozen=True)
class TransferSuggestion:
    """One proposed move, carrying both sites' cells it was derived from."""

    source: SiteStockCell
    destination: SiteStockCell
    quantity: int

    @property
    def from_location_id(self) -> str:
        return self.source.location_id

    @property
    def to_location_id(self) -> str:
        return self.destination.location_id

    @property
    def component_type(self) -> ComponentType:
        return self.source.component_type

    @property
    def blood_group(self) -> BloodGroup:
        return self.source.blood_group

    @property
    def from_available(self) -> int:
        return self.source.available

    @property
    def from_target(self) -> int:
        return self.source.target

    @property
    def to_available(self) -> int:
        return self.destination.available

    @property
    def to_target(self) -> int:
        return self.destination.target


def suggest_transfers(cells: tuple[SiteStockCell, ...]) -> tuple[TransferSuggestion, ...]:
    """Propose exact moves from sites above target to sites below it.

    Within each component/group cell, the largest shortage is filled
    first from the largest surplus (location id breaks ties, so the
    proposal is deterministic). A move never takes a source below its
    target nor lifts a destination above its target, so every
    suggested quantity is exactly ``min(surplus, shortage)`` at the
    moment it is proposed and applying all suggestions leaves no site
    worse off against its own target.
    """
    keys = [(cell.location_id, cell.component_type, cell.blood_group) for cell in cells]
    if len(set(keys)) != len(keys):
        reject("two stock cells for one site, component, and group", "duplicate_site_stock_cell")
    ordered = sorted(cells, key=lambda cell: (cell.component_type.value, cell.blood_group.value))
    suggestions: list[TransferSuggestion] = []
    for _cell_key, members in groupby(
            ordered, key=lambda cell: (cell.component_type, cell.blood_group)):
        group_cells = list(members)
        shortages = sorted((cell for cell in group_cells if cell.shortage > 0),
                           key=lambda cell: (-cell.shortage, cell.location_id))
        surpluses = sorted((cell for cell in group_cells if cell.surplus > 0),
                           key=lambda cell: (-cell.surplus, cell.location_id))
        remaining_short = {cell.location_id: cell.shortage for cell in shortages}
        remaining_surplus = {cell.location_id: cell.surplus for cell in surpluses}
        for destination in shortages:
            for source in surpluses:
                move = min(remaining_short[destination.location_id],
                           remaining_surplus[source.location_id])
                if move <= 0:
                    continue
                suggestions.append(TransferSuggestion(source, destination, move))
                remaining_short[destination.location_id] -= move
                remaining_surplus[source.location_id] -= move
    return tuple(suggestions)


def require_receipt_moments(picked_at: datetime, received_at: datetime) -> None:
    """A receipt cannot precede the pick it reconciles."""
    require_all_aware(picked_at, received_at)
    if received_at < picked_at:
        reject("receipt is before the units were picked", "receipt_before_pick")
