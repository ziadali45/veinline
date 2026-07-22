"""Inter-site transfer request, unit, and picking records.

Split from veinline.transfers, which keeps receipt reconciliation
and stock-balancing suggestions and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from veinline import validation
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.failures import block, reject
from veinline.orders import Urgency
from veinline.placement import StockUnit
from veinline.records import Noted
from veinline.stock import fefo_key
from veinline.timeutil import require_aware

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


