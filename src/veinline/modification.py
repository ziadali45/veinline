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

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.records import Noted, Reasoned
from veinline.validation import ParseableEnum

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


class ModificationType(ParseableEnum):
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


class OrderStatus(ParseableEnum):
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
