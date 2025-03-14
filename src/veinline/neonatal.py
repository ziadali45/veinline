"""Neonatal and paediatric transfusion: weight-based volumes and rules.

Volumes are exact fractions, never floats: a weight is stored in whole
grams and a dose is ``weight_grams * ml_per_kg / 1000`` as a
:class:`~fractions.Fraction`, rounded up to the whole millilitre only
when an aliquot is drawn, so rounding can never under-dose an infant.
Patients are opaque references exactly like recipients; no names.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from veinline.blood import COMPONENT_SPECS, BloodGroup, ComponentType, compatible
from veinline.components import ComponentStatus, ComponentUnit
from veinline.failures import block, reject
from veinline.orders import normalise_antigens
from veinline.preparation import MAX_SPLIT_UNACCOUNTED_ML, SPLIT_LOSS_ML
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text

# Standard top-up dose per component and the per-kilogram ceiling a
# single prescribed aliquot may not cross without a different order.
ML_PER_KG: dict[ComponentType, int] = {
    ComponentType.WHOLE_BLOOD: 10, ComponentType.RED_CELLS: 15, ComponentType.PLASMA: 10,
    ComponentType.PLATELETS: 10, ComponentType.CRYOPRECIPITATE: 5,
}
MAX_ML_PER_KG: dict[ComponentType, int] = {
    ComponentType.WHOLE_BLOOD: 20, ComponentType.RED_CELLS: 20, ComponentType.PLASMA: 20,
    ComponentType.PLATELETS: 15, ComponentType.CRYOPRECIPITATE: 10,
}
MIN_WEIGHT_GRAMS, MAX_WEIGHT_GRAMS = 300, 100_000
NEONATE_MAX_AGE_DAYS, INFANT_MAX_AGE_DAYS = 28, 364
MAX_ALIQUOTS_PER_SET, MIN_ALIQUOT_ML = 8, 5
# A neonate's red cells must be fresh: collected within this many days.
NEONATAL_FRESH_DAYS = 7
CELLULAR = frozenset({ComponentType.WHOLE_BLOOD, ComponentType.RED_CELLS,
                      ComponentType.PLATELETS})


def _require_aliquot_ml(aliquot_ml: int) -> None:
    if aliquot_ml < MIN_ALIQUOT_ML:
        reject(f"aliquot {aliquot_ml}ml under {MIN_ALIQUOT_ML}ml minimum",
               "aliquot_under_volume")


def validate_weight_grams(weight_grams: int) -> int:
    return require_int_range(weight_grams, "weight_grams", minimum=MIN_WEIGHT_GRAMS,
                             maximum=MAX_WEIGHT_GRAMS,
                             message=f"weight {weight_grams}g outside neonatal/paediatric range")


def parse_weight_kg(text: str) -> int:
    """Exact kilograms to grams; more than gram precision is refused."""
    try:
        kilograms = Decimal(text.strip())
    except InvalidOperation:
        reject(f"weight {text!r} is not a number of kilograms", "bad_weight")
    grams = kilograms * 1000
    if not kilograms.is_finite() or grams != grams.to_integral_value():
        reject(f"weight {text!r}kg is not a whole number of grams", "bad_weight")
    return validate_weight_grams(int(grams))


@dataclass(frozen=True)
class _ComponentTyped:
    component_type: ComponentType


@dataclass(frozen=True)
class _BloodGrouped:
    blood_group: BloodGroup


@dataclass(frozen=True)
class _PatientRef:
    patient_ref: str


@dataclass(frozen=True)
class _Expiring:
    expires_at: datetime


@dataclass(frozen=True)
class _ExactVolume:
    exact_ml: Fraction
    weight_grams: int

    @property
    def rounded_up_ml(self) -> int:
        """Whole millilitres to draw: the exact volume rounded up."""
        return -(-self.exact_ml.numerator // self.exact_ml.denominator)


@dataclass(frozen=True)
class VolumeCalculation(_ComponentTyped, _ExactVolume):
    ml_per_kg: int

    @property
    def dose_ml(self) -> int:
        return self.rounded_up_ml


def dose_volume(component_type: ComponentType, weight_grams: int) -> VolumeCalculation:
    validate_weight_grams(weight_grams)
    per_kg = ML_PER_KG[component_type]
    exact = Fraction(weight_grams * per_kg, 1000)
    return VolumeCalculation(exact, weight_grams, component_type, per_kg)


@dataclass(frozen=True)
class ExchangeCalculation(_ExactVolume):
    blood_volume_ml_per_kg: int
    exchange_volumes: Fraction
    blood_volume_ml: Fraction

    @property
    def exchange_ml(self) -> int:
        return self.rounded_up_ml


def exchange_volume(weight_grams: int, *, blood_volume_ml_per_kg: int = 85,
                    exchange_volumes: Fraction = Fraction(2)) -> ExchangeCalculation:
    """Exchange-transfusion volume from the infant's blood volume.

    A term neonate carries about 85 ml/kg of blood (a preterm infant
    nearer 95); a double-volume exchange replaces twice that. The
    factor is an explicit input, never a hidden constant, and the
    arithmetic stays fractional until the final round-up.
    """
    validate_weight_grams(weight_grams)
    require_int_range(blood_volume_ml_per_kg, "blood_volume_ml_per_kg", minimum=70, maximum=100,
                      message=f"blood volume factor {blood_volume_ml_per_kg}ml/kg implausible")
    if not Fraction(1, 2) <= exchange_volumes <= Fraction(3):
        reject(f"exchange of {exchange_volumes} blood volumes is outside 1/2..3",
               "exchange_volumes_out_of_range")
    blood = Fraction(weight_grams * blood_volume_ml_per_kg, 1000)
    return ExchangeCalculation(blood * exchange_volumes, weight_grams,
                               blood_volume_ml_per_kg, exchange_volumes, blood)


@dataclass(frozen=True)
class NeonatalPatient(_BloodGrouped, _PatientRef):
    date_of_birth: date
    weight_grams: int
    registered_at: datetime
    registered_by: str
    notes: str = ""


def _require_not_adult(born: date, on: date) -> None:
    if on >= _eighteenth_birthday(born):
        reject("patient is an adult; neonatal/paediatric service ends at 18", "patient_adult")


def _eighteenth_birthday(born: date) -> date:
    try:
        return born.replace(year=born.year + 18)
    except ValueError:  # 29 February: of age on 28 February in common years
        return born.replace(year=born.year + 18, day=28)


def validate_patient(patient: NeonatalPatient) -> NeonatalPatient:
    require_aware(patient.registered_at)
    validate_weight_grams(patient.weight_grams)
    if patient.date_of_birth > patient.registered_at.date():
        reject("date of birth is after registration", "date_of_birth_in_future")
    _require_not_adult(patient.date_of_birth, patient.registered_at.date())
    return replace(patient, patient_ref=require_identifier(patient.patient_ref, "patient_ref"),
                   registered_by=require_text(patient.registered_by, "registered_by"),
                   notes=patient.notes.strip())


def age_days(patient: NeonatalPatient, on: date) -> int:
    if on < patient.date_of_birth:
        reject(f"{patient.patient_ref} was not born on {on.isoformat()}", "before_date_of_birth")
    return (on - patient.date_of_birth).days


def age_band(patient: NeonatalPatient, on: date) -> str:
    days = age_days(patient, on)
    if days <= NEONATE_MAX_AGE_DAYS:
        return "neonate"
    return "infant" if days <= INFANT_MAX_AGE_DAYS else "child"


@dataclass(frozen=True)
class NeonatalRequirements:
    irradiated: bool = False
    cmv_negative: bool = False
    max_age_days: int | None = None
    required_antigens: tuple[str, ...] = ()


def validate_requirements(requirements: NeonatalRequirements,
                          component_type: ComponentType) -> NeonatalRequirements:
    if requirements.irradiated and component_type is not ComponentType.RED_CELLS:
        reject("only red cells can be required irradiated", "irradiation_not_applicable")
    if requirements.max_age_days is not None:
        shelf = COMPONENT_SPECS[component_type].shelf_life_days
        require_int_range(requirements.max_age_days, "max_age_days", minimum=1, maximum=shelf,
                          message=f"fresh-unit limit {requirements.max_age_days}d outside "
                                  f"1..{shelf} for {component_type.value}")
    antigens = normalise_antigens(requirements.required_antigens)
    return replace(requirements, required_antigens=antigens)


@dataclass(frozen=True)
class NeonatalOrder:
    requirements: NeonatalRequirements
    calculation: VolumeCalculation
    aliquot_ml: int
    aliquot_count: int
    age_days: int
    band: str

    @property
    def component_type(self) -> ComponentType:
        return self.calculation.component_type


def _neonate_rules(component_type: ComponentType, requirements: NeonatalRequirements) -> None:
    """Non-negotiable rules for a baby of 28 days or younger."""
    if component_type is ComponentType.RED_CELLS and not requirements.irradiated:
        reject("neonatal red cells must be irradiated", "neonatal_irradiation_required")
    if component_type in CELLULAR and not requirements.cmv_negative:
        reject("neonatal cellular components must be CMV-negative", "neonatal_cmv_required")
    if component_type in CELLULAR and (requirements.max_age_days is None
                                       or requirements.max_age_days > NEONATAL_FRESH_DAYS):
        reject(f"neonatal cellular components must be fresh (<= {NEONATAL_FRESH_DAYS} days)",
               "neonatal_fresh_unit_required")


def validate_neonatal_order(patient: NeonatalPatient, component_type: ComponentType,
                            requirements: NeonatalRequirements, *, at: datetime,
                            aliquot_count: int = 1,
                            requested_ml: int | None = None) -> NeonatalOrder:
    """Validate one aliquot order against dose ceilings and baby rules."""
    require_aware(at)
    checked = validate_requirements(requirements, component_type)
    days, band = age_days(patient, at.date()), age_band(patient, at.date())
    _require_not_adult(patient.date_of_birth, at.date())
    if band == "neonate":
        _neonate_rules(component_type, checked)
    require_int_range(aliquot_count, "aliquot_count", minimum=1, maximum=MAX_ALIQUOTS_PER_SET,
                      message=f"aliquot count {aliquot_count} outside 1..{MAX_ALIQUOTS_PER_SET}")
    calculation = dose_volume(component_type, patient.weight_grams)
    aliquot_ml = calculation.dose_ml if requested_ml is None else requested_ml
    ceiling = Fraction(patient.weight_grams * MAX_ML_PER_KG[component_type], 1000)
    _require_aliquot_ml(aliquot_ml)
    if Fraction(aliquot_ml) > ceiling:
        reject(f"aliquot {aliquot_ml}ml exceeds {MAX_ML_PER_KG[component_type]}ml/kg ceiling "
               f"for a {patient.weight_grams}g patient", "aliquot_over_weight_ceiling")
    return NeonatalOrder(checked, calculation, aliquot_ml, aliquot_count, days, band)


# Once a pack is opened, sterility is on a clock: an open-system
# aliquot expires this many hours after opening, whatever the parent
# label says. Closed-system satellite packs keep the parent expiry.
OPENED_ALIQUOT_HOURS: dict[ComponentType, int] = {
    ComponentType.WHOLE_BLOOD: 24, ComponentType.RED_CELLS: 24, ComponentType.PLASMA: 24,
    ComponentType.PLATELETS: 4, ComponentType.CRYOPRECIPITATE: 6,
}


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
