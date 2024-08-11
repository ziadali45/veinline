"""Hospital customers and their blood orders.

An order is a hospital's request for components for named patients.
Patients are opaque references only: the service never stores patient
names, so ``patient_ref`` is the hospital's own identifier, validated
for shape and otherwise treated as an uninterpreted label. The order
state machine is derived from allocation/issue progress (see
``derive_order_status``) rather than set by hand, so the stored status
can never claim fulfilment the unit records do not support.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum

from veinline.blood import BloodGroup, ComponentType
from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import parse_enum, require_identifier, require_text

MAX_ORDER_LINE_QUANTITY = 100
MAX_ORDER_LINES = 50

# Antigens a hospital may require a unit to lack. A closed list keeps a
# misspelt requirement from silently matching nothing at allocation.
KNOWN_ANTIGENS = frozenset(
    {"C", "c", "E", "e", "K", "k", "Fya", "Fyb", "Jka", "Jkb", "S", "s", "M", "N", "Lea", "Leb"}
)


class HospitalStatus(Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    CLOSED = "closed"

    @classmethod
    def parse(cls, text: str) -> HospitalStatus:
        return parse_enum(cls, text, field="hospital_status")


# Closed is terminal: a hospital that left the service never reopens
# under the same identity, so its order history stays unambiguous.
_HOSPITAL_TRANSITIONS: dict[HospitalStatus, frozenset[HospitalStatus]] = {
    HospitalStatus.ACTIVE: frozenset({HospitalStatus.SUSPENDED, HospitalStatus.CLOSED}),
    HospitalStatus.SUSPENDED: frozenset({HospitalStatus.ACTIVE, HospitalStatus.CLOSED}),
    HospitalStatus.CLOSED: frozenset(),
}


def hospital_transition_refusal(current: HospitalStatus, target: HospitalStatus) -> str | None:
    if target is current:
        return "hospital_status_unchanged"
    if target not in _HOSPITAL_TRANSITIONS[current]:
        return "hospital_transition_forbidden"
    return None


@dataclass(frozen=True)
class Hospital:
    hospital_id: str
    name: str
    status: HospitalStatus = HospitalStatus.ACTIVE
    contact: str = ""
    notes: str = ""


def validate_hospital(hospital: Hospital) -> Hospital:
    return replace(
        hospital,
        hospital_id=require_identifier(hospital.hospital_id, "hospital_id"),
        name=require_text(hospital.name, "hospital_name"),
        contact=hospital.contact.strip(),
        notes=hospital.notes.strip(),
    )


class Urgency(Enum):
    ROUTINE = "routine"
    URGENT = "urgent"
    EMERGENCY = "emergency"

    @classmethod
    def parse(cls, text: str) -> Urgency:
        return parse_enum(cls, text, field="urgency")

    @property
    def reservation_hours(self) -> int:
        """How long allocated units stay reserved before release.

        Emergency reservations are short because the units are expected
        to move immediately; holding scarce stock for days on a routine
        order would starve other hospitals, so even routine caps at
        three days.
        """
        return _RESERVATION_HOURS[self]


_RESERVATION_HOURS = {Urgency.EMERGENCY: 4, Urgency.URGENT: 24, Urgency.ROUTINE: 72}


class OrderStatus(Enum):
    PLACED = "placed"
    PARTIALLY_ALLOCATED = "partially_allocated"
    ALLOCATED = "allocated"
    PARTIALLY_ISSUED = "partially_issued"
    ISSUED = "issued"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

    @classmethod
    def parse(cls, text: str) -> OrderStatus:
        return parse_enum(cls, text, field="order_status")

    @property
    def is_open(self) -> bool:
        return self not in (OrderStatus.COMPLETED, OrderStatus.CANCELLED)


@dataclass(frozen=True)
class HospitalOrder:
    order_id: str
    hospital_id: str
    status: OrderStatus
    urgency: Urgency
    placed_at: datetime
    required_by: datetime
    placed_by: str
    notes: str = ""


@dataclass(frozen=True)
class OrderLine:
    """One component request for one patient within an order.

    ``antibody_screen_negative`` and ``patient_group_confirmed`` are the
    hospital laboratory's attestations that electronic issue relies on;
    they are recorded per line because they describe the patient sample,
    not the order as a whole.
    """

    line_id: str
    order_id: str
    component_type: ComponentType
    patient_group: BloodGroup
    patient_ref: str
    quantity: int
    required_by: datetime
    antibody_screen_negative: bool = False
    patient_group_confirmed: bool = False
    required_antigens: tuple[str, ...] = ()
    irradiated_required: bool = False
    washed_required: bool = False
    notes: str = ""


def normalise_antigens(required: tuple[str, ...]) -> tuple[str, ...]:
    """Validate antigen names against the closed list, preserving case.

    Antigen names are case-sensitive (``C`` and ``c`` are different
    antigens), so they are never upper-cased into each other; only
    surrounding whitespace is stripped.
    """
    cleaned = tuple(name.strip() for name in required)
    unknown = [name for name in cleaned if name not in KNOWN_ANTIGENS]
    if unknown:
        known = ", ".join(sorted(KNOWN_ANTIGENS))
        reject(f"unknown antigen(s) {unknown}; expected from {known}", "unknown_antigen")
    if len(set(cleaned)) != len(cleaned):
        reject("required antigens must not repeat", "duplicate_antigen_requirement")
    return cleaned


def validate_order_line(line: OrderLine, *, placed_at: datetime) -> OrderLine:
    require_aware(placed_at)
    require_aware(line.required_by)
    if not 1 <= line.quantity <= MAX_ORDER_LINE_QUANTITY:
        reject(
            f"line quantity {line.quantity} outside 1..{MAX_ORDER_LINE_QUANTITY}",
            "order_quantity_out_of_range",
        )
    if line.required_by <= placed_at:
        reject("line required_by must be after the order was placed", "required_by_not_future")
    if line.irradiated_required and line.component_type is not ComponentType.RED_CELLS:
        reject("only red cells can be required irradiated", "irradiation_not_applicable")
    if line.washed_required and line.component_type is not ComponentType.RED_CELLS:
        reject("only red cells can be required washed", "washing_not_applicable")
    return replace(
        line,
        line_id=require_identifier(line.line_id, "line_id"),
        order_id=require_identifier(line.order_id, "order_id"),
        patient_ref=require_identifier(line.patient_ref, "patient_ref"),
        required_antigens=normalise_antigens(line.required_antigens),
        notes=line.notes.strip(),
    )


def validate_order(
    order: HospitalOrder, lines: tuple[OrderLine, ...]
) -> tuple[HospitalOrder, tuple[OrderLine, ...]]:
    """Normalise an order with its lines, refusing inconsistent intake.

    A new order always starts ``placed``; allocation moves it on. Line
    deadlines may be earlier than the order deadline (theatre lists
    stagger) but never later, because the order deadline is the promise
    the hospital plans around.
    """
    require_aware(order.placed_at)
    require_aware(order.required_by)
    if order.status is not OrderStatus.PLACED:
        reject("a new order starts placed; allocation moves it on", "order_must_start_placed")
    if order.required_by <= order.placed_at:
        reject("order required_by must be after placed_at", "required_by_not_future")
    if not lines:
        reject("an order needs at least one line", "order_without_lines")
    if len(lines) > MAX_ORDER_LINES:
        reject(f"an order may have at most {MAX_ORDER_LINES} lines", "too_many_order_lines")
    cleaned_order = replace(
        order,
        order_id=require_identifier(order.order_id, "order_id"),
        hospital_id=require_identifier(order.hospital_id, "hospital_id"),
        placed_by=require_text(order.placed_by, "placed_by"),
        notes=order.notes.strip(),
    )
    cleaned_lines = tuple(validate_order_line(line, placed_at=order.placed_at) for line in lines)
    if len({line.line_id for line in cleaned_lines}) != len(cleaned_lines):
        reject("order line ids must be unique within the order", "duplicate_order_line")
    for line in cleaned_lines:
        if line.order_id != cleaned_order.order_id:
            reject(f"line {line.line_id} belongs to {line.order_id}", "order_line_mismatch")
        if line.required_by > order.required_by:
            reject(f"line {line.line_id} is due after the order", "line_required_by_after_order")
    return cleaned_order, cleaned_lines


@dataclass(frozen=True)
class LineProgress:
    """Fulfilment counts for one line, from allocation/issue records.

    ``allocated`` counts units currently reserved and not yet issued;
    issued units are counted separately so coverage is their sum.
    """

    line_id: str
    quantity: int
    allocated: int
    issued: int

    @property
    def covered(self) -> int:
        return self.allocated + self.issued

    @property
    def shortfall(self) -> int:
        return max(0, self.quantity - self.covered)

    @property
    def fully_covered(self) -> bool:
        return self.covered >= self.quantity

    @property
    def fully_issued(self) -> bool:
        return self.issued >= self.quantity


def derive_order_status(current: OrderStatus, progress: tuple[LineProgress, ...]) -> OrderStatus:
    """The status the fulfilment counts support.

    Cancelled and completed are sticky human decisions. Everything else
    follows the counts, including backwards: releasing the last
    reservation returns an allocated order to placed, which is the
    honest state for the hospital to see.
    """
    if current in (OrderStatus.CANCELLED, OrderStatus.COMPLETED):
        return current
    if progress and all(line.fully_issued for line in progress):
        return OrderStatus.ISSUED
    if any(line.issued > 0 for line in progress):
        return OrderStatus.PARTIALLY_ISSUED
    if progress and all(line.fully_covered for line in progress):
        return OrderStatus.ALLOCATED
    if any(line.allocated > 0 for line in progress):
        return OrderStatus.PARTIALLY_ALLOCATED
    return OrderStatus.PLACED


def order_cancel_refusal(current: OrderStatus, progress: tuple[LineProgress, ...]) -> str | None:
    """Cancelling is refused once anything has been issued.

    Issued units are physically with the hospital; cancelling the
    paperwork would orphan them. They come back through returns, and
    the order then completes or stays partially issued on record.
    """
    if current is OrderStatus.CANCELLED:
        return "order_already_cancelled"
    if current is OrderStatus.COMPLETED:
        return "order_already_completed"
    if any(line.issued > 0 for line in progress):
        return "order_has_issued_units"
    return None
