"""Neonatal aliquot planning and unit suitability.

Patients and orders live in veinline.neonatal_patient and are
re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from veinline.blood import compatible
from veinline.components import ComponentStatus, ComponentUnit
from veinline.failures import block
from veinline.neonatal_patient import (
    CELLULAR,
    INFANT_MAX_AGE_DAYS,
    MAX_ALIQUOTS_PER_SET,
    MAX_ML_PER_KG,
    MAX_WEIGHT_GRAMS,
    MIN_ALIQUOT_ML,
    MIN_WEIGHT_GRAMS,
    ML_PER_KG,
    NEONATAL_FRESH_DAYS,
    NEONATE_MAX_AGE_DAYS,
    OPENED_ALIQUOT_HOURS,
    ExchangeCalculation,
    NeonatalOrder,
    NeonatalPatient,
    NeonatalRequirements,
    VolumeCalculation,
    _BloodGrouped,
    _ComponentTyped,
    _Expiring,
    _require_aliquot_ml,
    age_band,
    age_days,
    dose_volume,
    exchange_volume,
    parse_weight_kg,
    validate_neonatal_order,
    validate_patient,
    validate_requirements,
    validate_weight_grams,
)
from veinline.preparation import MAX_SPLIT_UNACCOUNTED_ML, SPLIT_LOSS_ML
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    require_int_range,
)

__all__ = [
    "CELLULAR",
    "INFANT_MAX_AGE_DAYS",
    "MAX_ALIQUOTS_PER_SET",
    "MAX_ML_PER_KG",
    "MAX_WEIGHT_GRAMS",
    "MIN_ALIQUOT_ML",
    "MIN_WEIGHT_GRAMS",
    "ML_PER_KG",
    "NEONATAL_FRESH_DAYS",
    "NEONATE_MAX_AGE_DAYS",
    "OPENED_ALIQUOT_HOURS",
    "AliquotPlan",
    "AliquotStatus",
    "ExchangeCalculation",
    "NeonatalOrder",
    "NeonatalPatient",
    "NeonatalRequirements",
    "UnitFacts",
    "VolumeCalculation",
    "age_band",
    "age_days",
    "aliquot_expiry",
    "dose_volume",
    "exchange_volume",
    "facts_from_unit",
    "max_aliquots",
    "neonatal_refusal",
    "parse_weight_kg",
    "plan_aliquots",
    "rank_suitable",
    "validate_neonatal_order",
    "validate_patient",
    "validate_requirements",
    "validate_weight_grams",
]

class AliquotStatus(ParseableEnum):
    RESERVED = "reserved"
    ISSUED = "issued"
    TRANSFUSED = "transfused"


@dataclass(frozen=True)
class AliquotPlan(_Expiring):
    """Equal aliquots from one parent for one infant (single donor)."""

    parent_unit_id: str
    volumes_ml: tuple[int, ...]
    remainder_ml: int
    dedicated: bool
    closed_system: bool

    @property
    def total_ml(self) -> int:
        return sum(self.volumes_ml)


def aliquot_expiry(parent: ComponentUnit, *, at: datetime, closed_system: bool) -> datetime:
    if closed_system:
        return parent.expires_at
    opened_cap = at + timedelta(hours=OPENED_ALIQUOT_HOURS[parent.component_type])
    return min(parent.expires_at, opened_cap)


def plan_aliquots(parent: ComponentUnit, *, aliquot_ml: int, count: int, at: datetime,
                  dedicated: bool = True, closed_system: bool = True) -> AliquotPlan:
    """Split plan for a dedicated set; remainder is never re-stocked.

    The aliquots plus the shared 5 ml split loss must account for the
    parent within the same 30 ml the adult split allows, so a set
    cannot quietly waste most of a unit: pick a smaller parent or
    more aliquots. A dedicated set's remainder is discarded with the
    parent rather than returned to stock for another patient.
    """
    require_aware(at)
    if parent.status is not ComponentStatus.AVAILABLE:
        block(f"{parent.unit_id} is {parent.status.value}, not available",
              "unit_not_available")
    require_int_range(count, "aliquot_count", minimum=1, maximum=MAX_ALIQUOTS_PER_SET,
                      message=f"aliquot count {count} outside 1..{MAX_ALIQUOTS_PER_SET}")
    _require_aliquot_ml(aliquot_ml)
    parent.ensure_ready_at(at)
    remainder = parent.volume_ml - aliquot_ml * count - SPLIT_LOSS_ML
    if remainder < 0:
        block(f"{count} x {aliquot_ml}ml plus {SPLIT_LOSS_ML}ml loss exceeds "
              f"{parent.unit_id} {parent.volume_ml}ml", "aliquot_set_exceeds_parent")
    if remainder > MAX_SPLIT_UNACCOUNTED_ML:
        block(f"{remainder}ml of {parent.unit_id} would be wasted; plan more aliquots "
              f"or a smaller unit", "aliquot_remainder_too_large")
    expires = aliquot_expiry(parent, at=at, closed_system=closed_system)
    return AliquotPlan(expires, parent.unit_id, (aliquot_ml,) * count, remainder,
                       dedicated, closed_system)


def max_aliquots(parent_volume_ml: int, aliquot_ml: int) -> int:
    """Whole aliquots one parent can yield after split loss, capped."""
    _require_aliquot_ml(aliquot_ml)
    return max(0, min(MAX_ALIQUOTS_PER_SET,
                      (parent_volume_ml - SPLIT_LOSS_ML) // aliquot_ml))


@dataclass(frozen=True)
class UnitFacts(_Expiring, _BloodGrouped, _ComponentTyped):
    """Selection view of a unit: typing, CMV flag, and donor identity."""

    unit_id: str
    status: ComponentStatus
    volume_ml: int
    collected_at: datetime
    irradiated: bool = False
    cmv_negative: bool | None = None
    antigen_negative: frozenset[str] = frozenset()
    donor_id: str | None = None


def facts_from_unit(unit: ComponentUnit, *, cmv_negative: bool | None,
                    antigen_negative: frozenset[str], donor_id: str | None) -> UnitFacts:
    return UnitFacts(unit.component_type, unit.blood_group, unit.expires_at, unit.unit_id,
                     unit.status, unit.volume_ml, unit.collected_at,
                     irradiated=unit.irradiated_at is not None, cmv_negative=cmv_negative,
                     antigen_negative=antigen_negative, donor_id=donor_id)


def neonatal_refusal(patient: NeonatalPatient, order: NeonatalOrder, facts: UnitFacts,
                     *, at: datetime) -> str | None:
    """Why this unit cannot serve the order, or None when it can.

    An unrecorded CMV result refuses a CMV-negative order exactly as
    a positive one does: absence of evidence is not evidence here.
    Freshness is exact to the instant: collected ``max_age_days``
    before ``at`` still serves, one second older does not.
    """
    require_aware(at)
    req = order.requirements
    remainder = facts.volume_ml - order.aliquot_ml * order.aliquot_count - SPLIT_LOSS_ML
    checks = (
        (facts.component_type is not order.component_type, "component_mismatch"),
        (facts.status is not ComponentStatus.AVAILABLE, "unit_not_available"),
        (facts.expires_at <= at, "component_expired"),
        (not compatible(facts.blood_group, patient.blood_group, order.component_type),
         "group_incompatible"),
        (req.irradiated and not facts.irradiated, "irradiation_requirement_unmet"),
        (req.cmv_negative and facts.cmv_negative is not True, "cmv_requirement_unmet"),
        (req.max_age_days is not None
         and facts.collected_at + timedelta(days=req.max_age_days) < at, "unit_too_old"),
        (not set(req.required_antigens) <= facts.antigen_negative,
         "antigen_requirement_unmet"),
        (remainder < 0, "aliquot_set_exceeds_parent"),
        (remainder > MAX_SPLIT_UNACCOUNTED_ML, "aliquot_remainder_too_large"),
    )
    return next((code for failed, code in checks if failed), None)


def rank_suitable(patient: NeonatalPatient, order: NeonatalOrder,
                  candidates: tuple[UnitFacts, ...], *, at: datetime) -> tuple[UnitFacts, ...]:
    """Suitable units in taking order: exact group first, then FEFO."""
    eligible = [c for c in candidates if neonatal_refusal(patient, order, c, at=at) is None]
    return tuple(sorted(eligible, key=lambda c: (
        c.blood_group is not patient.blood_group, c.expires_at, c.unit_id)))
