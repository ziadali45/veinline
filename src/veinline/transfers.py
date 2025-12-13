"""Inter-site stock transfers: requests, picking, receipt, suggestions.

A "site" is a storage location holding available stock (a refrigerator,
freezer, or platelet incubator at one centre); transport boxes and
quarantine stores are transit and segregation, never sites. A transfer
moves exact quantities of one component type and blood group from one
site to another so stock can be rebalanced before it expires where it
sits or runs out where it is needed.

Picking is FEFO among the source site's available units, with one
extra guard the shelf list does not need: a picked unit must still
have strictly more than the minimum remaining shelf life when it
*arrives*, so a transfer never delivers stock the receiving site
cannot realistically use. Receipt reconciles every picked unit to
exactly one outcome -- received intact, damaged, or short (missing);
nothing is silently assumed. Only a receipt with every unit intact
closes as ``received``; any damaged or short unit closes the transfer
as ``short_received`` because the usable quantity fell short of what
was dispatched.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import groupby

from veinline import validation
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.failures import block, reject
from veinline.orders import Urgency
from veinline.placement import StockUnit
from veinline.records import Noted
from veinline.stock import fefo_key
from veinline.timeutil import require_all_aware, require_aware

MAX_TRANSFER_QUANTITY = 10_000
MAX_SITE_TARGET_UNITS = 100_000
# Default shelf life that must remain on arrival. Three days gives the
# receiving site a realistic window to allocate and issue; short-lived
# components (platelets) are picked with a lower explicit minimum.
DEFAULT_MIN_SHELF_HOURS = 72
MAX_MIN_SHELF_HOURS = 24 * 90


class TransferStatus(validation.ParseableEnum):
    REQUESTED = "requested"
    APPROVED = "approved"
    PICKED = "picked"
    IN_TRANSIT = "in_transit"
    RECEIVED = "received"
    SHORT_RECEIVED = "short_received"
    CANCELLED = "cancelled"

    @property
    def is_open(self) -> bool:
        return self not in (
            TransferStatus.RECEIVED, TransferStatus.SHORT_RECEIVED, TransferStatus.CANCELLED,
        )


# Cancellation is possible until dispatch: once units are in transit
# they can only be received and reconciled, never written off by
# cancelling the paperwork. Received, short-received, and cancelled
# are terminal so a closed transfer's history stays unambiguous.
_TRANSFER_TRANSITIONS: dict[TransferStatus, frozenset[TransferStatus]] = {
    TransferStatus.REQUESTED: frozenset({TransferStatus.APPROVED, TransferStatus.CANCELLED}),
    TransferStatus.APPROVED: frozenset({TransferStatus.PICKED, TransferStatus.CANCELLED}),
    TransferStatus.PICKED: frozenset({TransferStatus.IN_TRANSIT, TransferStatus.CANCELLED}),
    TransferStatus.IN_TRANSIT: frozenset(
        {TransferStatus.RECEIVED, TransferStatus.SHORT_RECEIVED}),
    TransferStatus.RECEIVED: frozenset(),
    TransferStatus.SHORT_RECEIVED: frozenset(),
    TransferStatus.CANCELLED: frozenset(),
}


def transfer_transition_refusal(current: TransferStatus, target: TransferStatus) -> str | None:
    """Stable refusal code for a status change, or None when allowed."""
    return validation.transition_refusal(current, target, _TRANSFER_TRANSITIONS, entity="transfer")


class TransferUnitOutcome(validation.ParseableEnum):
    # Picked and held for this transfer; released back to the source
    # shelf when a picked transfer is cancelled before dispatch.
    PICKED = "picked"
    RELEASED = "released"
    RECEIVED = "received"
    DAMAGED = "damaged"
    SHORT = "short"


@dataclass(frozen=True)
class TransferRequest:
    transfer_id: str
    from_location_id: str
    to_location_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    quantity: int
    urgency: Urgency
    status: TransferStatus
    requested_at: datetime
    requested_by: str
    notes: str = ""
    approved_at: datetime | None = None
    picked_at: datetime | None = None
    dispatched_at: datetime | None = None
    received_at: datetime | None = None
    cancelled_at: datetime | None = None
    box_location_id: str | None = None
    cancel_reason: str = ""


def validate_transfer_request(request: TransferRequest) -> TransferRequest:
    """Return a normalised new request or raise with a stable code."""
    transfer_id = validation.require_identifier(request.transfer_id, "transfer_id")
    from_location = validation.require_identifier(request.from_location_id, "from_location_id")
    to_location = validation.require_identifier(request.to_location_id, "to_location_id")
    if from_location == to_location:
        reject(f"transfer source and destination are both {from_location}",
               "transfer_same_location")
    quantity = validation.require_int_range(request.quantity, "quantity", minimum=1,
                                 maximum=MAX_TRANSFER_QUANTITY)
    require_aware(request.requested_at)
    requested_by = validation.require_text(request.requested_by, "requested_by")
    return replace(request, transfer_id=transfer_id, from_location_id=from_location,
                   to_location_id=to_location, quantity=quantity,
                   requested_by=requested_by, notes=request.notes.strip())


@dataclass(frozen=True)
class TransferUnit(Noted):
    """One picked unit on a transfer and what became of it."""

    transfer_id: str
    unit_id: str
    outcome: TransferUnitOutcome
    picked_at: datetime
    received_at: datetime | None = None


@dataclass(frozen=True)
class SiteStockTarget:
    """How many issuable units one site should hold of one cell."""

    location_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    target_units: int


def validate_site_target(target: SiteStockTarget) -> SiteStockTarget:
    location_id = validation.require_identifier(target.location_id, "location_id")
    checked = validation.require_int_range(target.target_units, "target_units", minimum=0,
                                maximum=MAX_SITE_TARGET_UNITS)
    return replace(target, location_id=location_id, target_units=checked)


def select_transfer_units(
    candidates: tuple[StockUnit, ...], *, quantity: int, arrival_at: datetime,
    min_shelf_hours: int = DEFAULT_MIN_SHELF_HOURS,
) -> tuple[StockUnit, ...]:
    """Pick ``quantity`` units FEFO, or refuse the whole pick.

    Only available units whose expiry is strictly more than
    ``min_shelf_hours`` past the expected arrival are eligible: a unit
    expiring exactly at the minimum has no usable margin left. The
    pick is all-or-nothing -- a partial pick would silently change
    the approved quantity, so a shortfall is reported with the exact
    eligible count and the operator re-requests or waits.
    """
    require_aware(arrival_at)
    shelf = validation.require_int_range(min_shelf_hours, "min_shelf_hours", minimum=0,
                              maximum=MAX_MIN_SHELF_HOURS)
    deadline = arrival_at + timedelta(hours=shelf)
    eligible = sorted(
        (unit for unit in candidates
         if unit.status is ComponentStatus.AVAILABLE and unit.expires_at > deadline),
        key=fefo_key)
    if len(eligible) < quantity:
        block(f"transfer needs {quantity} units with more than {shelf}h of shelf life "
              f"on arrival at {arrival_at.isoformat()}; only {len(eligible)} eligible",
              "insufficient_transfer_stock")
    return tuple(eligible[:quantity])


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
