"""Component modification orders: prescribed processing, exact expiry.

A modification is ordered, approved by a second person, performed,
and only then written onto the unit: the order is the prescription
and the audit trail, never a note scribbled after the fact. Each
type applies to named components only -- irradiation to cellular
components (plasma carries no viable lymphocytes to inactivate),
washing and volume reduction to red cells and platelets, aliquoting
to red cells split into paediatric volumes, leukodepletion to
cellular components before or after storage. Pathogen reduction is
not ordered here: it has its own treatment area with method
protocols, and an order naming it is refused with a hand-off code
rather than duplicated under a second name.

Modification never extends expiry. Irradiated red cells expire 28
days after irradiation or at the original expiry, whichever is
sooner; washed components and open-system work expire 24 hours
after completion, capped the same way; closed-system aliquots
inherit the parent expiry exactly. Parameters are validated
exactly -- a dose, cycle count, or volume outside its band is
refused, never clamped into range, and a parameter belonging to
another type is refused rather than ignored.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from fractions import Fraction

from veinline import validation
from veinline.blood import ComponentType
from veinline.components import (
    IRRADIATED_RED_CELL_DAYS,
    WASHED_RED_CELL_HOURS,
    ComponentUnit,
)
from veinline.failures import block, reject
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_all_aware, require_aware

CELLULAR = frozenset({ComponentType.WHOLE_BLOOD, ComponentType.RED_CELLS,
                      ComponentType.PLATELETS})
OPEN_SYSTEM_HOURS = 24
# Red cells are irradiated within 14 days of collection; later
# irradiation cannot recover the potassium and haemolysis cost.
IRRADIATION_WINDOW_DAYS = 14
# Pre-storage leukodepletion is filtration at manufacture, inside
# 48 hours of collection; after that it is post-storage by name.
PRE_STORAGE_WINDOW_HOURS = 48
DOSE_GY_RANGE = (25, 50)
WASH_CYCLES_RANGE = (1, 3)
ALIQUOT_COUNT_RANGE = (2, 8)
ALIQUOT_VOLUME_RANGE = (10, 60)
MAX_RESIDUAL_ML = 30
# Volume reduction removes supernatant, not cells: the target keeps
# between two fifths and nine tenths of the parent volume.
TARGET_FRACTION_RANGE = (Fraction(2, 5), Fraction(9, 10))
# Leukodepleted means under one million residual leukocytes a unit.
MAX_RESIDUAL_LEUKOCYTES = 999_999


class ModificationType(validation.ParseableEnum):
    IRRADIATION = "irradiation"
    WASHING = "washing"
    VOLUME_REDUCTION = "volume_reduction"
    ALIQUOTING = "aliquoting"
    LEUKODEPLETION_PRE_STORAGE = "leukodepletion_pre_storage"
    LEUKODEPLETION_POST_STORAGE = "leukodepletion_post_storage"
    PATHOGEN_REDUCTION = "pathogen_reduction"

    @property
    def is_leukodepletion(self) -> bool:
        return self in {ModificationType.LEUKODEPLETION_PRE_STORAGE,
                        ModificationType.LEUKODEPLETION_POST_STORAGE}


ALLOWED_COMPONENTS: dict[ModificationType, frozenset[ComponentType]] = {
    ModificationType.IRRADIATION: CELLULAR,
    ModificationType.WASHING: frozenset({ComponentType.RED_CELLS,
                                         ComponentType.PLATELETS}),
    ModificationType.VOLUME_REDUCTION: frozenset({ComponentType.RED_CELLS,
                                                  ComponentType.PLATELETS}),
    ModificationType.ALIQUOTING: frozenset({ComponentType.RED_CELLS}),
    ModificationType.LEUKODEPLETION_PRE_STORAGE: CELLULAR,
    ModificationType.LEUKODEPLETION_POST_STORAGE: CELLULAR,
    # Ordered through the pathogen area, never here.
    ModificationType.PATHOGEN_REDUCTION: frozenset(),
}

# Shelf life that must remain when an order is accepted, so the work
# and a transfusion can still happen inside the shortened expiry.
MIN_REMAINING_HOURS: dict[ModificationType, int] = {
    ModificationType.IRRADIATION: 48,
    ModificationType.WASHING: 12,
    ModificationType.VOLUME_REDUCTION: 12,
    ModificationType.ALIQUOTING: 24,
    ModificationType.LEUKODEPLETION_PRE_STORAGE: 48,
    ModificationType.LEUKODEPLETION_POST_STORAGE: 12,
    ModificationType.PATHOGEN_REDUCTION: 0,
}


class OrderStatus(validation.ParseableEnum):
    REQUESTED = "requested"
    APPROVED = "approved"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"

    @property
    def is_open(self) -> bool:
        return self in {OrderStatus.REQUESTED, OrderStatus.APPROVED,
                        OrderStatus.IN_PROGRESS}


TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.REQUESTED: frozenset({OrderStatus.APPROVED, OrderStatus.REJECTED,
                                      OrderStatus.CANCELLED}),
    OrderStatus.APPROVED: frozenset({OrderStatus.IN_PROGRESS, OrderStatus.CANCELLED}),
    OrderStatus.IN_PROGRESS: frozenset({OrderStatus.COMPLETED, OrderStatus.CANCELLED}),
    OrderStatus.COMPLETED: frozenset(),
    OrderStatus.REJECTED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}


@dataclass(frozen=True)
class ModificationOrder(Noted):
    """One prescribed modification of one unit, with its lifecycle."""

    order_id: str
    unit_id: str
    component_type: ComponentType
    modification_type: ModificationType
    requested_by: str
    requested_at: datetime
    collected_at: datetime
    original_expires_at: datetime
    parent_volume_ml: int
    status: OrderStatus = OrderStatus.REQUESTED
    dose_gy: int = 0
    wash_cycles: int = 0
    target_volume_ml: int = 0
    aliquot_volumes_ml: tuple[int, ...] = ()
    open_system: bool = False
    filter_lot: str = ""
    residual_leukocytes: int = 0
    decision_by: str = ""
    decision_at: datetime | None = None
    decision_reason: str = ""
    started_by: str = ""
    started_at: datetime | None = None
    completed_by: str = ""
    completed_at: datetime | None = None
    modified_expires_at: datetime | None = None
    residual_ml: int | None = None
    actor: str = ""


@dataclass(frozen=True)
class AliquotChild(Noted):
    """One paediatric aliquot cut from a parent unit by an order."""

    aliquot_id: str
    order_id: str
    parent_unit_id: str
    sequence: int
    volume_ml: int
    expires_at: datetime
    actor: str = ""


@dataclass(frozen=True)
class OrderStanding(Reasoned):
    """Whether an order still has time and life to be performed."""

    order_id: str
    status: OrderStatus
    actionable: bool
    remaining_hours: Fraction


def allowed(modification_type: ModificationType,
            component_type: ComponentType) -> bool:
    """True when this modification may be ordered for this component."""
    return component_type in ALLOWED_COMPONENTS[modification_type]


def aliquot_residual(parent_volume_ml: int,
                     volumes_ml: tuple[int, ...]) -> int:
    """Exact residual: aliquots plus residual equal the parent."""
    return parent_volume_ml - sum(volumes_ml)


def _refuse_foreign_parameters(order: ModificationOrder,
                               own: frozenset[str]) -> None:
    """Refuse parameters belonging to another modification type."""
    supplied = {
        "dose_gy": order.dose_gy != 0,
        "wash_cycles": order.wash_cycles != 0,
        "target_volume_ml": order.target_volume_ml != 0,
        "aliquot_volumes_ml": bool(order.aliquot_volumes_ml),
        "open_system": order.open_system,
        "filter_lot": bool(order.filter_lot.strip()),
    }
    for name, present in supplied.items():
        if present and name not in own:
            reject(f"{name} does not belong to a "
                   f"{order.modification_type.value} order",
                   "modification_parameter_not_applicable")


def _validate_parameters(order: ModificationOrder) -> None:
    """Exact parameter bands per type; nothing is clamped."""
    kind = order.modification_type
    if kind is ModificationType.IRRADIATION:
        _refuse_foreign_parameters(order, frozenset({"dose_gy"}))
        validation.require_int_range(order.dose_gy, "dose_gy", minimum=DOSE_GY_RANGE[0],
                          maximum=DOSE_GY_RANGE[1],
                          code="modification_dose_out_of_range")
    elif kind is ModificationType.WASHING:
        _refuse_foreign_parameters(order, frozenset({"wash_cycles"}))
        validation.require_int_range(order.wash_cycles, "wash_cycles",
                          minimum=WASH_CYCLES_RANGE[0],
                          maximum=WASH_CYCLES_RANGE[1],
                          code="modification_wash_cycles_out_of_range")
    elif kind is ModificationType.VOLUME_REDUCTION:
        _refuse_foreign_parameters(
            order, frozenset({"target_volume_ml", "open_system"}))
        fraction = Fraction(order.target_volume_ml, order.parent_volume_ml)
        if not TARGET_FRACTION_RANGE[0] <= fraction <= TARGET_FRACTION_RANGE[1]:
            reject(f"target {order.target_volume_ml}ml of "
                   f"{order.parent_volume_ml}ml is outside "
                   f"{TARGET_FRACTION_RANGE[0]}..{TARGET_FRACTION_RANGE[1]} "
                   "of the parent", "modification_target_out_of_range")
    elif kind is ModificationType.ALIQUOTING:
        _refuse_foreign_parameters(
            order, frozenset({"aliquot_volumes_ml", "open_system"}))
        validation.require_int_range(len(order.aliquot_volumes_ml), "aliquot_count",
                          minimum=ALIQUOT_COUNT_RANGE[0],
                          maximum=ALIQUOT_COUNT_RANGE[1],
                          code="modification_aliquot_count_out_of_range")
        for volume in order.aliquot_volumes_ml:
            validation.require_int_range(volume, "aliquot_volume_ml",
                              minimum=ALIQUOT_VOLUME_RANGE[0],
                              maximum=ALIQUOT_VOLUME_RANGE[1],
                              code="modification_aliquot_volume_out_of_range")
        residual = aliquot_residual(order.parent_volume_ml,
                                    order.aliquot_volumes_ml)
        if residual < 0:
            reject(f"aliquots exceed the {order.parent_volume_ml}ml parent",
                   "modification_aliquots_exceed_parent")
        if residual > MAX_RESIDUAL_ML:
            reject(f"residual {residual}ml over {MAX_RESIDUAL_ML}ml; "
                   "material must not vanish unrecorded",
                   "modification_residual_too_large")
    elif kind.is_leukodepletion:
        _refuse_foreign_parameters(order, frozenset({"filter_lot"}))
        validation.require_identifier(order.filter_lot, "filter_lot")


def _check_windows(order: ModificationOrder, at: datetime) -> None:
    """Collection-age windows judged at the moment of the work."""
    kind = order.modification_type
    if (kind is ModificationType.IRRADIATION
            and order.component_type is ComponentType.RED_CELLS
            and at > order.collected_at + timedelta(days=IRRADIATION_WINDOW_DAYS)):
        block("red cells are irradiated within "
              f"{IRRADIATION_WINDOW_DAYS} days of collection",
              "modification_irradiation_window_missed")
    if (kind is ModificationType.LEUKODEPLETION_PRE_STORAGE
            and at > order.collected_at
            + timedelta(hours=PRE_STORAGE_WINDOW_HOURS)):
        block("pre-storage leukodepletion is filtration within "
              f"{PRE_STORAGE_WINDOW_HOURS} hours of collection; "
              "order post-storage instead",
              "modification_pre_storage_window_missed")


def _check_remaining(order: ModificationOrder, at: datetime) -> None:
    minimum = MIN_REMAINING_HOURS[order.modification_type]
    if order.original_expires_at - at < timedelta(hours=minimum):
        block(f"{order.modification_type.value} needs {minimum} hours of "
              "shelf life remaining to accept the order",
              "modification_insufficient_shelf_life")


def validate_request(order: ModificationOrder,
                     unit: ComponentUnit) -> ModificationOrder:
    """Judge a new order against the unit it names, exactly."""
    kind = order.modification_type
    if kind is ModificationType.PATHOGEN_REDUCTION:
        reject("pathogen reduction is ordered through the pathogen "
               "area (pathogen treat), not as a modification order",
               "modification_pathogen_reduction_handoff")
    if not allowed(kind, unit.component_type):
        reject(f"{kind.value} is not allowed for "
               f"{unit.component_type.value}",
               "modification_not_allowed_for_component")
    if order.component_type is not unit.component_type:
        reject("order component type does not match the unit",
               "modification_component_mismatch")
    if order.parent_volume_ml != unit.volume_ml:
        reject("order parent volume does not match the unit",
               "modification_volume_mismatch")
    if order.original_expires_at != unit.expires_at:
        reject("order expiry snapshot does not match the unit",
               "modification_expiry_mismatch")
    if order.collected_at != unit.collected_at:
        reject("order collection snapshot does not match the unit",
               "modification_collection_mismatch")
    unit.ensure_live("modification_unit_not_live")
    unit.ensure_ready_at(order.requested_at)
    if kind is ModificationType.IRRADIATION and unit.irradiated_at is not None:
        block(f"unit {unit.unit_id} is already irradiated",
              "already_irradiated")
    if kind is ModificationType.WASHING and unit.washed_at is not None:
        block(f"unit {unit.unit_id} is already washed", "already_washed")
    _validate_parameters(order)
    _check_windows(order, order.requested_at)
    _check_remaining(order, order.requested_at)
    require_all_aware(order.requested_at, order.collected_at,
                      order.original_expires_at)
    return validation.cleaned_record(order, order_id=validation.require_identifier,
                          unit_id=validation.require_identifier,
                          requested_by=validation.require_identifier,
                          filter_lot=order.filter_lot.strip())


def modified_expiry(order: ModificationOrder,
                    completed_at: datetime) -> datetime:
    """Expiry after modification: capped, never extended."""
    require_aware(completed_at)
    kind = order.modification_type
    if kind is ModificationType.PATHOGEN_REDUCTION:
        reject("pathogen reduction expiry is set by the pathogen area",
               "modification_pathogen_reduction_handoff")
    cap: datetime | None = None
    if (kind is ModificationType.IRRADIATION
            and order.component_type is ComponentType.RED_CELLS):
        cap = completed_at + timedelta(days=IRRADIATED_RED_CELL_DAYS)
    elif kind is ModificationType.WASHING:
        cap = completed_at + timedelta(hours=WASHED_RED_CELL_HOURS)
    elif kind is ModificationType.LEUKODEPLETION_POST_STORAGE or (
            kind in {ModificationType.VOLUME_REDUCTION,
                     ModificationType.ALIQUOTING} and order.open_system):
        cap = completed_at + timedelta(hours=OPEN_SYSTEM_HOURS)
    if cap is None:
        return order.original_expires_at
    return min(order.original_expires_at, cap)


def _move(order: ModificationOrder, target: OrderStatus, actor: str,
          at: datetime, *, segregated: bool = False) -> str:
    """Guard one lifecycle move; return the cleaned actor."""
    who = validation.require_identifier(actor, "actor")
    require_aware(at)
    validation.ensure_transition(order.status, target, TRANSITIONS,
                      entity="modification_order")
    if segregated and who == order.requested_by:
        block("the approver must differ from the requester",
              "modification_self_approval")
    previous = order.started_at or order.decision_at or order.requested_at
    if at < previous:
        reject("lifecycle moment precedes the previous step",
               "modification_out_of_order")
    return who


def approve(order: ModificationOrder, *, actor: str,
            at: datetime) -> ModificationOrder:
    """Approve a requested order; never by its own requester."""
    who = _move(order, OrderStatus.APPROVED, actor, at, segregated=True)
    _check_windows(order, at)
    _check_remaining(order, at)
    return replace(order, status=OrderStatus.APPROVED, decision_by=who,
                   decision_at=at, actor=who)


def reject_order(order: ModificationOrder, *, actor: str, at: datetime,
                 reason: str) -> ModificationOrder:
    """Reject a requested order with a stated reason, segregated."""
    who = _move(order, OrderStatus.REJECTED, actor, at, segregated=True)
    return replace(order, status=OrderStatus.REJECTED, decision_by=who,
                   decision_at=at, decision_reason=validation.require_text(reason, "reason"),
                   actor=who)


def cancel(order: ModificationOrder, *, actor: str, at: datetime,
           reason: str) -> ModificationOrder:
    """Cancel an open order with a stated reason."""
    who = _move(order, OrderStatus.CANCELLED, actor, at)
    return replace(order, status=OrderStatus.CANCELLED, decision_by=who,
                   decision_at=at, decision_reason=validation.require_text(reason, "reason"),
                   actor=who)


def start(order: ModificationOrder, *, actor: str,
          at: datetime) -> ModificationOrder:
    """Begin an approved order inside its windows and shelf life."""
    who = _move(order, OrderStatus.IN_PROGRESS, actor, at)
    _check_windows(order, at)
    _check_remaining(order, at)
    return replace(order, status=OrderStatus.IN_PROGRESS, started_by=who,
                   started_at=at, actor=who)


def complete(order: ModificationOrder, *, actor: str, at: datetime,
             residual_leukocytes: int = 0) -> ModificationOrder:
    """Complete an in-progress order and cap the unit expiry.

    Leukodepletion records the measured residual count here, where
    it is known: a count at or over one million is a failed
    filtration, refused rather than recorded as leukodepleted.
    Other types must not carry a count.
    """
    who = _move(order, OrderStatus.COMPLETED, actor, at)
    _check_windows(order, at)
    if at >= order.original_expires_at:
        block("the unit expired before the modification completed",
              "modification_completed_after_expiry")
    if order.modification_type.is_leukodepletion:
        validation.require_int_range(residual_leukocytes, "residual_leukocytes",
                          minimum=1, maximum=MAX_RESIDUAL_LEUKOCYTES,
                          code="modification_residual_leukocytes_out_of_range")
    elif residual_leukocytes != 0:
        reject("residual_leukocytes belongs to leukodepletion only",
               "modification_parameter_not_applicable")
    # Caps are future instants and completion precedes the original
    # expiry, so the modified expiry always leaves usable life.
    expiry = modified_expiry(order, at)
    residual = (aliquot_residual(order.parent_volume_ml,
                                 order.aliquot_volumes_ml)
                if order.modification_type is ModificationType.ALIQUOTING
                else None)
    return replace(order, status=OrderStatus.COMPLETED, completed_by=who,
                   completed_at=at, modified_expires_at=expiry,
                   residual_leukocytes=residual_leukocytes,
                   residual_ml=residual, actor=who)


def aliquot_children(order: ModificationOrder) -> tuple[AliquotChild, ...]:
    """Child records for a completed aliquoting order, in sequence."""
    if order.modification_type is not ModificationType.ALIQUOTING:
        reject("only an aliquoting order has aliquot children",
               "modification_not_aliquoting")
    if order.status is not OrderStatus.COMPLETED or order.modified_expires_at is None:
        block("aliquot children exist only after completion",
              "modification_not_completed")
    return tuple(
        AliquotChild(aliquot_id=f"{order.order_id}-A{sequence}",
                     order_id=order.order_id, parent_unit_id=order.unit_id,
                     sequence=sequence, volume_ml=volume,
                     expires_at=order.modified_expires_at, actor=order.actor)
        for sequence, volume in enumerate(order.aliquot_volumes_ml, start=1))


def standing(order: ModificationOrder, *, at: datetime) -> OrderStanding:
    """Judge whether an order can still be performed at ``at``."""
    require_aware(at)
    remaining = Fraction(int((order.original_expires_at - at).total_seconds()),
                         3600)
    reasons: list[str] = []
    if not order.status.is_open:
        reasons.append("order_closed")
    if at >= order.original_expires_at:
        reasons.append("unit_expired")
    elif order.status.is_open and remaining < MIN_REMAINING_HOURS[
            order.modification_type]:
        reasons.append("insufficient_shelf_life")
    return OrderStanding(order_id=order.order_id, status=order.status,
                         actionable=not reasons, remaining_hours=remaining,
                         reason_codes=tuple(reasons))
