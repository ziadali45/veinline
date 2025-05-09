"""Massive transfusion protocol (MTP): activation, packs, and targets.

Activation is judged on two exact rules, documented here and nowhere
else. The ABC score gives one point each for a penetrating mechanism,
systolic blood pressure at or below 90 mmHg, heart rate at or above
120/min, and a positive FAST examination; a score of at least 2
predicts massive transfusion. Independently, a shock index (heart
rate divided by systolic pressure, kept as an exact ``Fraction``) of
at least 1 also meets criteria, so a blunt-injury patient whose ABC
score is low is not missed while their physiology deteriorates.
Meeting criteria recommends activation; it never activates by itself,
and a clinician may still activate below criteria with a recorded
override reason (see the store), because no score sees the patient.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction

from veinline.validation import ParseableEnum, require_identifier, require_int_range

# Outside these bands a vital sign is a capture error (wrong unit,
# transposed digits), not a bleeding patient, so it is refused rather
# than scored: a systolic pressure of 9 would otherwise max the ABC.
MIN_SYSTOLIC_BP, MAX_SYSTOLIC_BP = 30, 300
MIN_HEART_RATE, MAX_HEART_RATE = 20, 250
ABC_SBP_AT_OR_BELOW = 90
ABC_HEART_RATE_AT_OR_ABOVE = 120
ABC_ACTIVATION_SCORE = 2
SHOCK_INDEX_ACTIVATION = Fraction(1)


class Mechanism(ParseableEnum):
    PENETRATING = "penetrating"
    BLUNT = "blunt"
    OTHER = "other"


@dataclass(frozen=True)
class ActivationAssessment:
    """The bedside facts activation is judged on; patient is opaque."""

    patient_ref: str
    mechanism: Mechanism
    systolic_bp: int
    heart_rate: int
    fast_positive: bool = False


def validate_assessment(assessment: ActivationAssessment) -> ActivationAssessment:
    require_int_range(assessment.systolic_bp, "systolic_bp",
                      minimum=MIN_SYSTOLIC_BP, maximum=MAX_SYSTOLIC_BP)
    require_int_range(assessment.heart_rate, "heart_rate",
                      minimum=MIN_HEART_RATE, maximum=MAX_HEART_RATE)
    return replace(assessment,
                   patient_ref=require_identifier(assessment.patient_ref, "patient_ref"))


def abc_criteria(assessment: ActivationAssessment) -> tuple[str, ...]:
    """ABC criteria present, in score order; the score is their count."""
    checked = validate_assessment(assessment)
    present = (
        (checked.mechanism is Mechanism.PENETRATING, "penetrating_mechanism"),
        (checked.systolic_bp <= ABC_SBP_AT_OR_BELOW, "systolic_bp_at_or_below_90"),
        (checked.heart_rate >= ABC_HEART_RATE_AT_OR_ABOVE, "heart_rate_at_or_above_120"),
        (checked.fast_positive, "fast_positive"),
    )
    return tuple(code for holds, code in present if holds)


def shock_index(heart_rate: int, systolic_bp: int) -> Fraction:
    """Exact heart-rate/systolic-pressure ratio; never a float."""
    require_int_range(systolic_bp, "systolic_bp",
                      minimum=MIN_SYSTOLIC_BP, maximum=MAX_SYSTOLIC_BP)
    require_int_range(heart_rate, "heart_rate",
                      minimum=MIN_HEART_RATE, maximum=MAX_HEART_RATE)
    return Fraction(heart_rate, systolic_bp)


@dataclass(frozen=True)
class ActivationVerdict:
    """Whether criteria are met, and exactly which rules fired."""

    abc_score: int
    abc_criteria: tuple[str, ...]
    shock_index: Fraction
    criteria_met: bool
    reasons: tuple[str, ...]


def assess_activation(assessment: ActivationAssessment) -> ActivationVerdict:
    criteria = abc_criteria(assessment)
    index = shock_index(assessment.heart_rate, assessment.systolic_bp)
    reasons = tuple(code for holds, code in (
        (len(criteria) >= ABC_ACTIVATION_SCORE, "abc_score_at_least_2"),
        (index >= SHOCK_INDEX_ACTIVATION, "shock_index_at_least_1"),
    ) if holds)
    return ActivationVerdict(len(criteria), criteria, index, bool(reasons), reasons)
