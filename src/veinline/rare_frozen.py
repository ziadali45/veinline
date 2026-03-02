"""Frozen rare units: glycerolisation, storage, unit events.

A frozen unit claims a catalogue phenotype (``rare_phenotypes``)
and carries the glycerol method, storage temperature, and ten-year
expiry that make the claim usable years later; thaw/wash quality
checks live in ``rare_thaw``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from veinline import validation
from veinline.blood import BloodGroup
from veinline.failures import reject
from veinline.rare_phenotypes import (
    PhenotypeClaim,
    RarePhenotypeCode,
    cleaned_rare_record,
    require_definition_antigens,
)
from veinline.records import Noted
from veinline.timeutil import require_aware


class GlycerolMethod(validation.ParseableEnum):
    """High-glycerol (40%, -80C) or low-glycerol (20%, nitrogen) freezing."""

    HIGH_GLYCEROL = "high_glycerol"
    LOW_GLYCEROL = "low_glycerol"

    @property
    def nominal_pct(self) -> Fraction:
        return Fraction(40) if self is GlycerolMethod.HIGH_GLYCEROL else Fraction(20)

    @property
    def pct_band(self) -> tuple[Fraction, Fraction]:
        centre = self.nominal_pct
        return (centre - 5, centre + 5)

    @property
    def max_storage_celsius(self) -> Fraction:
        return Fraction(-65) if self is GlycerolMethod.HIGH_GLYCEROL else Fraction(-120)


class WashMethod(validation.ParseableEnum):
    """Closed automated wash (14 days) or manual open wash (24 hours)."""

    AUTOMATED_CLOSED = "automated_closed"
    MANUAL_OPEN = "manual_open"

    @property
    def post_thaw_hours(self) -> int:
        return 14 * 24 if self is WashMethod.AUTOMATED_CLOSED else 24


class FrozenUnitStatus(validation.ParseableEnum):
    FROZEN = "frozen"
    THAWED = "thawed"
    DISCARDED = "discarded"
    SHIPPED = "shipped"


# Frozen red cells keep for up to ten years glycerolised.
FROZEN_SHELF_LIFE_YEARS = 10
VOLUME_ML_BAND = (100, 500)


def derive_frozen_expiry(glycerolised_at: datetime) -> date:
    """Ten-year frozen expiry; 29 February lands on 28 February."""
    require_aware(glycerolised_at)
    frozen_on = glycerolised_at.date()
    try:
        return frozen_on.replace(year=frozen_on.year + FROZEN_SHELF_LIFE_YEARS)
    except ValueError:  # 29 February has no tenth anniversary
        return frozen_on.replace(year=frozen_on.year + FROZEN_SHELF_LIFE_YEARS, day=28)


@dataclass(frozen=True)
class FrozenRareUnit(PhenotypeClaim, Noted):
    """One glycerolised rare unit; source label may be another centre's."""

    frozen_unit_id: str  # frozen inventory label
    donor_id: str  # donor the unit came from
    phenotype_code: RarePhenotypeCode  # phenotype the unit answers
    blood_group: BloodGroup  # donor group, store-checked
    negative_antigens: tuple[str, ...]
    source_unit_id: str
    volume_ml: int
    glycerol_method: GlycerolMethod
    glycerol_pct: Fraction
    storage_location: str
    storage_celsius: Fraction
    status: FrozenUnitStatus
    glycerolised_at: datetime
    frozen_expires_on: date
    thawed_at: datetime | None
    post_thaw_expires_at: datetime | None
    actor: str

    def is_expired(self, on: date) -> bool:
        return self.status is FrozenUnitStatus.FROZEN and on > self.frozen_expires_on

    def remaining_frozen_days(self, on: date) -> int:
        return (self.frozen_expires_on - on).days


def validate_frozen_unit(unit: FrozenRareUnit) -> FrozenRareUnit:
    """Normalise a frozen unit, refusing method/expiry mismatches."""
    require_aware(unit.glycerolised_at)
    negatives = require_definition_antigens(unit.phenotype_code,
                                            unit.negative_antigens)
    validation.require_int_range(unit.volume_ml, "volume_ml", minimum=VOLUME_ML_BAND[0],
                      maximum=VOLUME_ML_BAND[1])
    validation.require_exact_in_band(unit.glycerol_pct, "glycerol_pct",
                          unit.glycerol_method.pct_band)
    validation.require_exact_in_band(unit.storage_celsius, "storage_celsius",
                          (Fraction(-196), unit.glycerol_method.max_storage_celsius))
    latest = derive_frozen_expiry(unit.glycerolised_at)
    if not unit.glycerolised_at.date() < unit.frozen_expires_on <= latest:
        reject(f"frozen expiry {unit.frozen_expires_on.isoformat()} is outside "
               f"the ten-year window ending {latest.isoformat()}",
               "implausible_frozen_expiry")
    _require_thaw_state(unit)
    return cleaned_rare_record(unit, frozen_unit_id=validation.require_identifier,
                               donor_id=validation.require_identifier,
                               source_unit_id=validation.require_identifier,
                               storage_location=validation.require_text,
                               negative_antigens=negatives)


def _require_thaw_state(unit: FrozenRareUnit) -> None:
    """Status and thaw timestamps must tell the same story."""
    if unit.status is FrozenUnitStatus.FROZEN:
        if unit.thawed_at is not None or unit.post_thaw_expires_at is not None:
            reject("a frozen unit cannot carry thaw timestamps",
                   "thaw_timestamps_on_frozen_unit")
        return
    if unit.status is FrozenUnitStatus.SHIPPED:
        return  # shipped frozen or after thaw; either story is coherent
    if unit.status is FrozenUnitStatus.THAWED:
        if unit.thawed_at is None or unit.post_thaw_expires_at is None:
            reject("a thawed unit needs thaw and post-thaw expiry timestamps",
                   "thawed_without_timestamps")
        require_aware(unit.thawed_at)
        require_aware(unit.post_thaw_expires_at)
        if unit.post_thaw_expires_at <= unit.thawed_at:
            reject("post-thaw expiry must be after the thaw", "post_thaw_expiry_order")


class RareUnitEventKind(validation.ParseableEnum):
    GLYCEROLISATION = "glycerolisation"
    DEGLYCEROLISATION = "deglycerolisation"


_EVENT_METHODS = {
    RareUnitEventKind.GLYCEROLISATION: frozenset(m.value for m in GlycerolMethod),
    RareUnitEventKind.DEGLYCEROLISATION: frozenset(m.value for m in WashMethod),
}


@dataclass(frozen=True)
class RareUnitEvent(Noted):
    """One (de)glycerolisation; glycerol_pct is added or residual."""

    event_id: str
    frozen_unit_id: str  # unit the event moved
    kind: RareUnitEventKind
    method: str
    occurred_at: datetime
    glycerol_pct: Fraction
    pre_volume_ml: int
    post_volume_ml: int
    actor: str


def validate_event(event: RareUnitEvent) -> RareUnitEvent:
    """Normalise an event, refusing a method its kind cannot claim."""
    require_aware(event.occurred_at)
    if event.method not in _EVENT_METHODS[event.kind]:
        allowed = ", ".join(sorted(_EVENT_METHODS[event.kind]))
        reject(f"{event.kind.value} method {event.method!r} is not one of {allowed}",
               "bad_rare_unit_method")
    validation.require_exact_in_band(event.glycerol_pct, "glycerol_pct",
                          (Fraction(0), Fraction(50)))
    for field in ("pre_volume_ml", "post_volume_ml"):
        validation.require_int_range(getattr(event, field), field,
                          minimum=VOLUME_ML_BAND[0], maximum=VOLUME_ML_BAND[1] + 100)
    return cleaned_rare_record(event, event_id=validation.require_identifier,
                          frozen_unit_id=validation.require_identifier)
