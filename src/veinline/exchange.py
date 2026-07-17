"""Red-cell exchange candidate-unit judgement.

Plan records live in veinline.exchange_plan, limits and physiology
in veinline.exchange_inputs, and performed sessions in
veinline.exchange_sessions; all are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline import validation
from veinline.blood import BloodGroup, red_cell_compatible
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
    PlanRef,
    UnitRef,
    fraction_range,
    fraction_remaining,
    nadler_blood_volume_ml,
    ordered_antigens,
    parse_antigen_list,
    parse_exchange_weight_kg,
    parse_haematocrit,
    parse_hbs_percent,
    projected_hbs,
)
from veinline.exchange_plan import (
    DonorUnitRequirement,
    ExchangePlan,
    build_plan,
    validate_plan,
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
from veinline.orders import normalise_antigens
from veinline.records import Reasoned
from veinline.validation import require_int_range

__all__ = [
    "CandidateUnit",
    "DonorUnitRequirement",
    "ExchangePlan",
    "UnitSuitability",
    "build_plan",
    "check_candidate_unit",
    "validate_plan",
]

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
    required = ordered_antigens((matched & patient_negative)
                                | set(plan.antibody_antigens))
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
