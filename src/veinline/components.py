"""Component units: identity, lifecycle states, and processing expiry rules.

A unit's expiry is never extended by processing. Irradiation, washing,
and thawing only cap the expiry derived at collection, so a processed
unit can never outlive the shelf life its collection date allows.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from veinline.blood import COMPONENT_SPECS, BloodGroup, ComponentType
from veinline.failures import block, reject
from veinline.records import Noted
from veinline.timeutil import require_all_aware, require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range

MAX_UNIT_VOLUME_ML = 2000


class ComponentStatus(ParseableEnum):
    QUARANTINED = "quarantined"
    AVAILABLE = "available"
    # Reserved units are allocated to a hospital order and held off the
    # available shelf until issued or the reservation lapses.
    RESERVED = "reserved"
    # Issued units have left the service with a hospital; they return
    # only through the returns path into return quarantine.
    ISSUED = "issued"
    RETURN_QUARANTINE = "return_quarantine"
    DISCARDED = "discarded"
    EXPIRED = "expired"
    # Pooled and split are consumption states: the physical material
    # lives on in child units, so the parent can never be issued.
    POOLED = "pooled"
    SPLIT = "split"

    @property
    def physically_stored(self) -> bool:
        """Units occupying shelf space in a storage location.

        Pooled/split units were consumed into other units and issued
        units are with a hospital; both keep their row for
        traceability but occupy no shelf, so capacity and occupancy
        counts exclude them.
        """
        return self not in (ComponentStatus.POOLED, ComponentStatus.SPLIT, ComponentStatus.ISSUED)


_ALLOWED_TRANSITIONS: dict[ComponentStatus, frozenset[ComponentStatus]] = {
    ComponentStatus.QUARANTINED: frozenset({
        ComponentStatus.AVAILABLE, ComponentStatus.DISCARDED, ComponentStatus.EXPIRED,
        ComponentStatus.POOLED, ComponentStatus.SPLIT,
    }),
    # Available units are released to stock; pooling is a preparation
    # step, so an available unit cannot go back into a pool. A safety
    # hold (haemovigilance recall of a sibling unit) returns it to
    # quarantine pending investigation.
    ComponentStatus.AVAILABLE: frozenset({
        ComponentStatus.RESERVED, ComponentStatus.QUARANTINED, ComponentStatus.DISCARDED,
        ComponentStatus.EXPIRED, ComponentStatus.SPLIT,
    }),
    # A reservation ends issued to the hospital, released back to
    # available stock, discarded/expired while held, or quarantined
    # by a recall, which cancels the reservation.
    ComponentStatus.RESERVED: frozenset({
        ComponentStatus.ISSUED, ComponentStatus.AVAILABLE, ComponentStatus.QUARANTINED,
        ComponentStatus.DISCARDED, ComponentStatus.EXPIRED,
    }),
    ComponentStatus.ISSUED: frozenset({ComponentStatus.RETURN_QUARANTINE}),
    # Returned units are re-released only after the return assessment;
    # otherwise they are discarded or expire in quarantine.
    ComponentStatus.RETURN_QUARANTINE: frozenset({
        ComponentStatus.AVAILABLE, ComponentStatus.DISCARDED, ComponentStatus.EXPIRED,
    }),
    # Statuses absent here are terminal: discarded, expired, pooled, split.
}

TERMINAL_STATUSES = frozenset(set(ComponentStatus) - set(_ALLOWED_TRANSITIONS))


class DiscardReason(ParseableEnum):
    REACTIVE_TEST = "reactive_test"
    GROUPING_DISCREPANCY = "grouping_discrepancy"
    UNDER_VOLUME = "under_volume"
    OVER_VOLUME = "over_volume"
    CLOTTED = "clotted"
    HAEMOLYSED = "haemolysed"
    BAG_DAMAGE = "bag_damage"
    TEMPERATURE_EXCURSION = "temperature_excursion"
    EXPIRED = "expired"
    QUALITY_FAILURE = "quality_failure"
    OTHER = "other"


@dataclass(frozen=True)
class ComponentUnit(Noted):
    """One physical bag, mirroring the ``component_units`` columns."""

    unit_id: str
    donation_id: str | None
    parent_unit_id: str | None
    component_type: ComponentType
    blood_group: BloodGroup
    status: ComponentStatus
    volume_ml: int
    collected_at: datetime
    expires_at: datetime
    created_at: datetime
    location_id: str | None = None
    discard_reason: DiscardReason | None = None
    irradiated_at: datetime | None = None
    washed_at: datetime | None = None
    frozen_at: datetime | None = None
    thawed_at: datetime | None = None

    def __post_init__(self) -> None:
        require_identifier(self.unit_id, "unit_id")
        require_int_range(
            self.volume_ml, "volume_ml", minimum=1, maximum=MAX_UNIT_VOLUME_ML,
            message=f"volume {self.volume_ml}ml outside 1..{MAX_UNIT_VOLUME_ML}",
        )
        require_all_aware(self.collected_at, self.expires_at, self.created_at)
        if self.expires_at <= self.collected_at:
            reject("unit expiry must be after collection", "expiry_not_after_collection")
        if self.created_at < self.collected_at:
            reject("unit cannot be created before collection", "created_before_collection")
        if self.status is ComponentStatus.DISCARDED and self.discard_reason is None:
            reject("a discarded unit must record its discard reason", "discard_reason_required")
        if self.status is not ComponentStatus.DISCARDED and self.discard_reason is not None:
            reject("discard reason on a live unit", "discard_reason_on_live_unit")
        processing_stamps = (self.irradiated_at, self.washed_at, self.frozen_at, self.thawed_at)
        for processing_stamp in processing_stamps:
            if processing_stamp is not None:
                require_aware(processing_stamp)
                if processing_stamp < self.collected_at:
                    reject("processing cannot precede collection", "processing_before_collection")
        if self.thawed_at is not None and (
            self.frozen_at is None or self.thawed_at < self.frozen_at
        ):
            reject("a thawed unit must have been frozen first", "thawed_before_frozen")

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def can_transition_to(self, target: ComponentStatus) -> bool:
        return target in _ALLOWED_TRANSITIONS.get(self.status, frozenset())

    def transition_to(
        self, target: ComponentStatus, *, discard_reason: DiscardReason | None = None
    ) -> ComponentUnit:
        if not self.can_transition_to(target):
            message = f"{self.unit_id}: {self.status.value} -> {target.value} refused"
            block(message, "invalid_component_transition")
        # Discarding without a reason is refused by the unit invariant,
        # so the reason travels with the transition itself.
        return replace(self, status=target, discard_reason=discard_reason)

    def ensure_live(self, code: str) -> None:
        """Refuse preparation work on a consumed or discarded unit."""
        if self.status not in (ComponentStatus.QUARANTINED, ComponentStatus.AVAILABLE):
            block(f"{self.unit_id} is {self.status.value}, not usable", code)

    def ensure_exists_at(self, at: datetime) -> None:
        require_aware(at)
        if at < self.created_at:
            block(f"{self.unit_id} did not exist at {at.isoformat()}", "processing_before_creation")

    def ensure_ready_at(self, at: datetime) -> None:
        """Refuse preparation before creation or at/after expiry."""
        self.ensure_exists_at(at)
        self.ensure_usable_at(at)

    def ensure_usable_at(self, at: datetime) -> None:
        """Refuse work on a unit at or after its expiry instant."""
        require_aware(at)
        if at >= self.expires_at:
            block(f"{self.unit_id} expired {self.expires_at.isoformat()}", "component_expired")


Units = tuple[ComponentUnit, ...]


def validate_discard(reason: DiscardReason, notes: str) -> str:
    """Return cleaned notes; ``other`` is meaningless without them."""
    cleaned = notes.strip()
    if reason is DiscardReason.OTHER and not cleaned:
        reject("discard reason 'other' requires explanatory notes", "discard_notes_required")
    return cleaned


IRRADIATED_RED_CELL_DAYS = 28
WASHED_RED_CELL_HOURS = 24
PLASMA_FREEZE_WINDOW_HOURS = 24
THAWED_PLASMA_DAYS = 5
THAWED_CRYOPRECIPITATE_HOURS = 6


class ProcessingAction(ParseableEnum):
    IRRADIATE = "irradiate"
    WASH = "wash"
    FREEZE = "freeze"
    THAW = "thaw"


def initial_expiry(component_type: ComponentType, collected_at: datetime) -> datetime:
    """Expiry at derivation: collection plus the type's shelf life."""
    require_aware(collected_at)
    return collected_at + timedelta(days=COMPONENT_SPECS[component_type].shelf_life_days)


def _require_red_cells(unit: ComponentUnit, verb: str, code: str) -> None:
    if unit.component_type is not ComponentType.RED_CELLS:
        block(f"only red cells may be {verb}", code)


def _require_plasma_or_cryoprecipitate(unit: ComponentUnit, verb: str, code: str) -> None:
    if unit.component_type not in (ComponentType.PLASMA, ComponentType.CRYOPRECIPITATE):
        block(f"only plasma and cryoprecipitate may be {verb}", code)


def _require_unstamped(processing_stamp: datetime | None, message: str, code: str) -> None:
    """Refuse repeating a processing step the unit already carries."""
    if processing_stamp is not None:
        block(message, code)


def _irradiate(unit: ComponentUnit, at: datetime) -> ComponentUnit:
    _require_red_cells(unit, "irradiated", "irradiation_not_applicable")
    already = f"unit {unit.unit_id} is already irradiated"
    _require_unstamped(unit.irradiated_at, already, "already_irradiated")
    irradiation_cap = at + timedelta(days=IRRADIATED_RED_CELL_DAYS)
    return replace(unit, irradiated_at=at, expires_at=min(unit.expires_at, irradiation_cap))


def _wash(unit: ComponentUnit, at: datetime) -> ComponentUnit:
    _require_red_cells(unit, "washed", "washing_not_applicable")
    _require_unstamped(unit.washed_at, f"unit {unit.unit_id} is already washed", "already_washed")
    wash_cap = at + timedelta(hours=WASHED_RED_CELL_HOURS)
    return replace(unit, washed_at=at, expires_at=min(unit.expires_at, wash_cap))


def _freeze(unit: ComponentUnit, at: datetime) -> ComponentUnit:
    _require_plasma_or_cryoprecipitate(unit, "frozen", "freezing_not_applicable")
    thawed_message = f"unit {unit.unit_id} was thawed and cannot be refrozen"
    _require_unstamped(unit.thawed_at, thawed_message, "already_thawed")
    _require_unstamped(unit.frozen_at, f"unit {unit.unit_id} is already frozen", "already_frozen")
    # Plasma frozen later than 24 hours after collection cannot be
    # claimed as fresh frozen plasma, so the freeze is refused rather
    # than silently producing a mislabelled unit.
    if unit.component_type is ComponentType.PLASMA:
        deadline = unit.collected_at + timedelta(hours=PLASMA_FREEZE_WINDOW_HOURS)
        if at > deadline:
            block("plasma must be frozen within 24 hours of collection", "freeze_window_missed")
    return replace(unit, frozen_at=at)


def _thaw(unit: ComponentUnit, at: datetime) -> ComponentUnit:
    _require_plasma_or_cryoprecipitate(unit, "thawed", "thawing_not_applicable")
    _require_unstamped(unit.thawed_at, f"unit {unit.unit_id} is already thawed", "already_thawed")
    if unit.frozen_at is None:
        block(f"unit {unit.unit_id} is not frozen", "not_frozen")
    if at < unit.frozen_at:
        block("a unit cannot thaw before it was frozen", "thaw_before_freeze")
    if unit.component_type is ComponentType.PLASMA:
        thaw_cap = at + timedelta(days=THAWED_PLASMA_DAYS)
    else:
        thaw_cap = at + timedelta(hours=THAWED_CRYOPRECIPITATE_HOURS)
    return replace(unit, thawed_at=at, expires_at=min(unit.expires_at, thaw_cap))


_PROCESSORS = {
    ProcessingAction.IRRADIATE: _irradiate,
    ProcessingAction.WASH: _wash,
    ProcessingAction.FREEZE: _freeze,
    ProcessingAction.THAW: _thaw,
}


def apply_processing(unit: ComponentUnit, action: ProcessingAction, at: datetime) -> ComponentUnit:
    """Return the unit after one processing step, expiry capped.

    Rules: irradiation (red cells only) caps expiry at the earlier of
    the original expiry and 28 days after irradiation; washing (red
    cells only) caps at 24 hours after washing; freezing plasma must
    happen within 24 hours of collection and leaves expiry unchanged;
    thawing caps plasma at 5 days and cryoprecipitate at 6 hours.
    """
    unit.ensure_live("component_not_processable")
    unit.ensure_ready_at(at)
    return _PROCESSORS[action](unit, at)
