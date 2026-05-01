"""Red-cell exchange planning for sickle-cell patients.

A plan answers, before a machine is booked, how much donor red-cell
volume must replace how much of the patient's own cells to bring
haemoglobin S (HbS) down to target without raising haematocrit into
hyperviscosity. Patient blood volume is Nadler's height/weight/sex
formula, not a flat ml/kg rule, and every derived volume is an exact
``Fraction``: the fraction of patient cells remaining (FCR) follows
from the HbS and haematocrit targets, donor red cells retained are
the target red-cell volume less the patient cells left, and the
projected post-exchange HbS is that identity read backwards. The
limits, parsing, and physiology live in ``veinline.exchange_inputs``
and are re-exported here; this module keeps the plan itself and the
candidate-unit judgement; performed sessions live in
``veinline.exchange_sessions`` and are likewise re-exported.

The plan is a net-replacement calculation. A continuous-exchange
machine also removes some donor cells it has just infused, so the
whole-blood volume it processes is recorded on the session and the
session is judged on measured post-exchange HbS and haematocrit,
never on processed volume alone. Iron is accounted on the same net
basis: exchange removes iron with the patient's cells, which is why
a haematocrit-neutral exchange is iron-neutral where a top-up
transfusion of the same donor volume is not.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from fractions import Fraction

from veinline import validation
from veinline.blood import BloodGroup, red_cell_compatible
from veinline.donors import Sex
from veinline.exchange_inputs import (
    HAEMATOCRIT_BAND,
    IRON_MG_PER_ML_RBC,
    MAX_HAEMATOCRIT_RISE,
    MAX_HEIGHT_CM,
    MAX_INITIAL_HAEMATOCRIT,
    MAX_TARGET_HAEMATOCRIT,
    MAX_TARGET_HBS,
    MAX_UNIT_AGE_DAYS,
    MAX_UNIT_VOLUME_ML,
    MAX_UNITS,
    MAX_WEIGHT_GRAMS,
    MIN_HEIGHT_CM,
    MIN_INITIAL_HAEMATOCRIT,
    MIN_INITIAL_HBS,
    MIN_TARGET_HAEMATOCRIT,
    MIN_TARGET_HBS,
    MIN_UNIT_VOLUME_ML,
    MIN_WEIGHT_GRAMS,
    UNIT_HAEMATOCRIT_RANGE,
    ExchangeIndication,
    MatchLevel,
    PatientRef,
    PlanRef,
    UnitRef,
    fraction_range,
    fraction_remaining,
    nadler_blood_volume_ml,
    parse_antigen_list,
    parse_exchange_weight_kg,
    parse_haematocrit,
    parse_hbs_percent,
    projected_hbs,
)
from veinline.exchange_sessions import (
    ExchangeOutcome,
    ExchangeSession,
    ExchangeSummary,
    SessionAssessment,
    assess_session,
    summarise,
    validate_session,
    verdict_text,
)
from veinline.failures import reject
from veinline.orders import normalise_antigens
from veinline.phenotypes import ANTIGEN_ORDER
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware
from veinline.validation import require_int_range


@dataclass(frozen=True)
class DonorUnitRequirement:
    """What every unit for one plan must be, besides ABO/Rh suitable."""

    units: int
    sickle_negative: bool
    leucodepleted: bool
    match_level: MatchLevel
    phenotype_match_antigens: tuple[str, ...]
    antibody_negative_antigens: tuple[str, ...]
    max_unit_age_days: int


@dataclass(frozen=True)
class ExchangePlan(Noted, PatientRef, PlanRef):
    """One planned exchange; derived volumes frozen beside the inputs.

    Freezing the exact fractions means a later coefficient or policy
    change never rewrites what a past plan prescribed, and
    ``validate_plan`` can prove the stored arithmetic still agrees
    with the inputs it was derived from.
    """

    indication: ExchangeIndication
    sex: Sex
    height_cm: int
    weight_grams: int
    blood_group: BloodGroup
    initial_haematocrit: Fraction
    target_haematocrit: Fraction
    initial_hbs: Fraction
    target_hbs: Fraction
    fraction_remaining: Fraction
    total_blood_volume_ml: Fraction
    initial_rbc_ml: Fraction
    target_rbc_ml: Fraction
    donor_rbc_ml: Fraction
    donor_unit_volume_ml: int
    donor_unit_haematocrit: Fraction
    units_required: int
    match_level: MatchLevel
    antibody_antigens: tuple[str, ...]
    sickle_negative: bool
    max_unit_age_days: int
    planned_on: date
    created_at: datetime
    created_by: str

    @property
    def patient_rbc_removed_ml(self) -> Fraction:
        return self.initial_rbc_ml * (1 - self.fraction_remaining)

    @property
    def whole_blood_removed_ml(self) -> Fraction:
        """Patient whole blood carrying the removed red cells."""
        return self.total_blood_volume_ml * (1 - self.fraction_remaining)

    @property
    def donor_volume_ml(self) -> Fraction:
        """Donor unit volume (cells plus additive) to infuse, net."""
        return self.donor_rbc_ml / self.donor_unit_haematocrit

    @property
    def unit_rbc_ml(self) -> Fraction:
        return self.donor_unit_volume_ml * self.donor_unit_haematocrit

    @property
    def supplied_rbc_ml(self) -> Fraction:
        return self.units_required * self.unit_rbc_ml

    @property
    def surplus_rbc_ml(self) -> Fraction:
        return self.supplied_rbc_ml - self.donor_rbc_ml

    @property
    def projected_hbs(self) -> Fraction:
        return projected_hbs(self.initial_hbs, self.fraction_remaining,
                             self.initial_haematocrit, self.target_haematocrit)

    @property
    def iron_removed_mg(self) -> Fraction:
        return self.patient_rbc_removed_ml * IRON_MG_PER_ML_RBC

    @property
    def iron_infused_mg(self) -> Fraction:
        return self.donor_rbc_ml * IRON_MG_PER_ML_RBC

    @property
    def net_iron_mg(self) -> Fraction:
        """Iron gained; zero when target haematocrit equals initial."""
        return self.iron_infused_mg - self.iron_removed_mg

    @property
    def requirement(self) -> DonorUnitRequirement:
        return DonorUnitRequirement(
            self.units_required, True, True, self.match_level,
            self.match_level.antigens, self.antibody_antigens, self.max_unit_age_days)


def _check_targets(plan: ExchangePlan) -> None:
    fraction_range(plan.initial_haematocrit, "initial_haematocrit",
                    MIN_INITIAL_HAEMATOCRIT, MAX_INITIAL_HAEMATOCRIT)
    if plan.target_haematocrit > MAX_TARGET_HAEMATOCRIT:
        reject(f"target haematocrit {plan.target_haematocrit} risks hyperviscosity; "
               f"ceiling is {MAX_TARGET_HAEMATOCRIT}", "target_haematocrit_too_high")
    fraction_range(plan.target_haematocrit, "target_haematocrit",
                    MIN_TARGET_HAEMATOCRIT, MAX_TARGET_HAEMATOCRIT)
    if plan.target_haematocrit - plan.initial_haematocrit > MAX_HAEMATOCRIT_RISE:
        reject("target haematocrit rises more than 0.10 above initial",
               "haematocrit_rise_too_large")
    fraction_range(plan.initial_hbs, "initial_hbs", MIN_INITIAL_HBS, Fraction(1))
    fraction_range(plan.target_hbs, "target_hbs", MIN_TARGET_HBS, MAX_TARGET_HBS)
    if plan.target_hbs >= plan.initial_hbs:
        reject("target HbS must be below initial HbS", "target_hbs_not_below_initial")
    fraction_range(plan.donor_unit_haematocrit, "donor_unit_haematocrit",
                    *UNIT_HAEMATOCRIT_RANGE)
    require_int_range(plan.donor_unit_volume_ml, "donor_unit_volume_ml",
                      minimum=MIN_UNIT_VOLUME_ML, maximum=MAX_UNIT_VOLUME_ML,
                      message=f"donor unit {plan.donor_unit_volume_ml}ml outside range")
    require_int_range(plan.max_unit_age_days, "max_unit_age_days", minimum=1,
                      maximum=MAX_UNIT_AGE_DAYS,
                      message=f"unit age limit {plan.max_unit_age_days}d outside range")
    if not plan.sickle_negative:
        reject("exchange units must be sickle-negative", "sickle_negative_required")
    normalise_antigens(plan.antibody_antigens)


def _derived(plan: ExchangePlan) -> tuple[Fraction, Fraction, Fraction, Fraction, Fraction, int]:
    remaining = fraction_remaining(plan.initial_hbs, plan.target_hbs,
                                   plan.initial_haematocrit, plan.target_haematocrit)
    blood_volume = nadler_blood_volume_ml(plan.sex, plan.height_cm, plan.weight_grams)
    initial_rbc = blood_volume * plan.initial_haematocrit
    target_rbc = blood_volume * plan.target_haematocrit
    donor_rbc = target_rbc - remaining * initial_rbc
    unit_rbc = plan.donor_unit_volume_ml * plan.donor_unit_haematocrit
    units = -(-donor_rbc // unit_rbc)
    if units > MAX_UNITS:
        reject(f"plan needs {units} units, above the {MAX_UNITS} sanity ceiling",
               "units_required_implausible")
    return remaining, blood_volume, initial_rbc, target_rbc, donor_rbc, int(units)


def validate_plan(plan: ExchangePlan) -> ExchangePlan:
    """Normalise a plan, proving its frozen arithmetic from its inputs."""
    require_aware(plan.created_at)
    _check_targets(plan)
    checked = validation.cleaned_record(
        plan, plan_id=validation.require_identifier,
        patient_ref=validation.require_identifier, created_by=validation.require_text,
        antibody_antigens=tuple(name for name in ANTIGEN_ORDER
                                if name in plan.antibody_antigens))
    expected = _derived(checked)
    stored = (checked.fraction_remaining, checked.total_blood_volume_ml,
              checked.initial_rbc_ml, checked.target_rbc_ml, checked.donor_rbc_ml,
              checked.units_required)
    if stored != expected:
        reject(f"plan {checked.plan_id} derived volumes disagree with its inputs",
               "plan_arithmetic_mismatch")
    return checked


def build_plan(plan_id: str, patient_ref: str, *, indication: ExchangeIndication, sex: Sex,
               height_cm: int, weight_grams: int, blood_group: BloodGroup,
               initial_haematocrit: Fraction, target_haematocrit: Fraction,
               initial_hbs: Fraction, target_hbs: Fraction, planned_on: date,
               created_at: datetime, created_by: str,
               donor_unit_volume_ml: int = 280,
               donor_unit_haematocrit: Fraction = Fraction(3, 5),
               match_level: MatchLevel = MatchLevel.RH_KELL,
               antibody_antigens: tuple[str, ...] = (),
               max_unit_age_days: int = 10, notes: str = "") -> ExchangePlan:
    """Plan one exchange from measured inputs; see module docstring."""
    draft = ExchangePlan(plan_id, patient_ref, indication, sex, height_cm, weight_grams,
                         blood_group, initial_haematocrit, target_haematocrit, initial_hbs,
                         target_hbs, Fraction(0), Fraction(0), Fraction(0), Fraction(0),
                         Fraction(0), donor_unit_volume_ml, donor_unit_haematocrit, 0,
                         match_level, antibody_antigens, True, max_unit_age_days,
                         planned_on, created_at, created_by, notes=notes)
    _check_targets(draft)
    remaining, blood_volume, initial_rbc, target_rbc, donor_rbc, units = _derived(draft)
    return validate_plan(replace(draft, fraction_remaining=remaining,
                                 total_blood_volume_ml=blood_volume,
                                 initial_rbc_ml=initial_rbc, target_rbc_ml=target_rbc,
                                 donor_rbc_ml=donor_rbc, units_required=units))



@dataclass(frozen=True)
class CandidateUnit(UnitRef):
    """One donor unit offered against a plan's requirement."""

    blood_group: BloodGroup
    sickle_negative: bool
    leucodepleted: bool
    negative_antigens: tuple[str, ...]
    age_days: int
    volume_ml: int
    haematocrit: Fraction


@dataclass(frozen=True)
class UnitSuitability(Reasoned, PlanRef, UnitRef):
    suitable: bool
    required_negative_antigens: tuple[str, ...]
    missing_antigens: tuple[str, ...]
    rbc_ml: Fraction


def check_candidate_unit(plan: ExchangePlan, candidate: CandidateUnit,
                         patient_negative_antigens: tuple[str, ...] | None = None,
                         ) -> UnitSuitability:
    """Judge one offered unit against a plan, reason by reason.

    Phenotype matching means the unit must lack the matched antigens
    the patient lacks, plus every antigen the patient has antibodies
    to. When the patient's own negative antigens are not supplied,
    the strict reading applies: the unit must lack every matched
    antigen. An antigen merely untyped on the unit is missing, never
    assumed negative.
    """
    validation.require_identifier(candidate.unit_id, "unit_id")
    require_int_range(candidate.age_days, "age_days", minimum=0, maximum=42,
                      message=f"unit age {candidate.age_days}d outside 0..42")
    require_int_range(candidate.volume_ml, "volume_ml", minimum=MIN_UNIT_VOLUME_ML,
                      maximum=MAX_UNIT_VOLUME_ML,
                      message=f"unit volume {candidate.volume_ml}ml outside range")
    fraction_range(candidate.haematocrit, "unit_haematocrit", *UNIT_HAEMATOCRIT_RANGE)
    normalise_antigens(candidate.negative_antigens)
    matched = set(plan.match_level.antigens)
    patient_negative = matched if patient_negative_antigens is None else set(
        normalise_antigens(patient_negative_antigens))
    required = tuple(name for name in ANTIGEN_ORDER
                     if name in (matched & patient_negative)
                     or name in plan.antibody_antigens)
    missing = tuple(name for name in required if name not in candidate.negative_antigens)
    candidate_reasons: list[str] = []
    if not red_cell_compatible(candidate.blood_group, plan.blood_group):
        candidate_reasons.append("blood_group_incompatible")
    if not candidate.sickle_negative:
        candidate_reasons.append("not_sickle_negative")
    if not candidate.leucodepleted:
        candidate_reasons.append("not_leucodepleted")
    if missing:
        candidate_reasons.append("phenotype_not_matched")
    if candidate.age_days > plan.max_unit_age_days:
        candidate_reasons.append("unit_too_old")
    return UnitSuitability(candidate.unit_id, plan.plan_id, not candidate_reasons,
                           required, missing,
                           candidate.volume_ml * candidate.haematocrit,
                           reason_codes=tuple(candidate_reasons))

__all__ = [
    "HAEMATOCRIT_BAND", "IRON_MG_PER_ML_RBC", "MAX_HAEMATOCRIT_RISE", "MAX_HEIGHT_CM",
    "MAX_INITIAL_HAEMATOCRIT", "MAX_TARGET_HAEMATOCRIT", "MAX_TARGET_HBS", "MAX_UNITS",
    "MAX_UNIT_AGE_DAYS", "MAX_UNIT_VOLUME_ML", "MAX_WEIGHT_GRAMS", "MIN_HEIGHT_CM",
    "MIN_INITIAL_HAEMATOCRIT", "MIN_INITIAL_HBS", "MIN_TARGET_HAEMATOCRIT",
    "MIN_TARGET_HBS", "MIN_UNIT_VOLUME_ML", "MIN_WEIGHT_GRAMS", "UNIT_HAEMATOCRIT_RANGE",
    "CandidateUnit", "DonorUnitRequirement", "ExchangeIndication", "ExchangeOutcome",
    "ExchangePlan", "ExchangeSession", "ExchangeSummary", "MatchLevel",
    "SessionAssessment", "UnitSuitability", "assess_session", "build_plan",
    "check_candidate_unit", "fraction_remaining", "nadler_blood_volume_ml",
    "parse_antigen_list", "parse_exchange_weight_kg", "parse_haematocrit",
    "parse_hbs_percent", "projected_hbs", "summarise", "validate_plan",
    "validate_session", "verdict_text",
]
