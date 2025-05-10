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


# One protocol pack is 6 red-cell units, 6 plasma units, and one
# apheresis platelet dose. A dose carries roughly six pooled platelet
# units, so counting it as six unit-equivalents makes the pack exactly
# 1:1:1 red cells : plasma : platelets; counting the dose as one
# would report a 6:6:1 ratio for the very pack designed to be balanced.
PACK_RED_CELLS = 6
PACK_PLASMA = 6
PACK_PLATELET_DOSES = 1
PLATELET_DOSE_EQUIVALENTS = 6
MAX_PACKS_PLANNED = 20
# Citrate in stored components chelates ionised calcium: a calcium
# adjunct rides with the first pack and again after every four
# red-cell units. Fibrinogen is assessed from the second pack, when
# dilution has had a pack to declare itself, and at every pack after.
CALCIUM_EVERY_RED_CELLS = 4
FIBRINOGEN_FROM_PACK = 2


class AdjunctKind(ParseableEnum):
    CALCIUM = "calcium"
    FIBRINOGEN = "fibrinogen"


@dataclass(frozen=True)
class AdjunctDue:
    """One scheduled adjunct, keyed to cumulative red cells transfused."""

    kind: AdjunctKind
    due_after_red_cells: int
    reason: str


@dataclass(frozen=True)
class PackPlan:
    """Exact composition of one pack and the cumulative plan to it."""

    pack_number: int
    red_cells: int
    plasma: int
    platelet_doses: int
    cumulative_red_cells: int
    cumulative_plasma: int
    cumulative_platelet_doses: int
    adjuncts: tuple[AdjunctDue, ...]

    @property
    def platelet_equivalents(self) -> int:
        return self.platelet_doses * PLATELET_DOSE_EQUIVALENTS

    @property
    def cumulative_platelet_equivalents(self) -> int:
        return self.cumulative_platelet_doses * PLATELET_DOSE_EQUIVALENTS


def _calcium_points(pack_number: int) -> tuple[int, ...]:
    """Cumulative red-cell counts at which calcium falls due in a pack."""
    start = (pack_number - 1) * PACK_RED_CELLS
    points = [0] if pack_number == 1 else []
    points.extend(point for point in range(start + 1, start + PACK_RED_CELLS + 1)
                  if point % CALCIUM_EVERY_RED_CELLS == 0)
    return tuple(points)


def adjuncts_for_pack(pack_number: int) -> tuple[AdjunctDue, ...]:
    require_int_range(pack_number, "pack_number", minimum=1, maximum=MAX_PACKS_PLANNED)
    due = [AdjunctDue(AdjunctKind.CALCIUM, point,
                      "with first pack" if point == 0 else
                      f"after {point} red-cell units (citrate load)")
           for point in _calcium_points(pack_number)]
    if pack_number >= FIBRINOGEN_FROM_PACK:
        due.append(AdjunctDue(AdjunctKind.FIBRINOGEN,
                              (pack_number - 1) * PACK_RED_CELLS,
                              f"assess fibrinogen before pack {pack_number}"))
    return tuple(sorted(due, key=lambda item: (item.due_after_red_cells, item.kind.value)))


def plan_pack(pack_number: int) -> PackPlan:
    """The standard balanced pack; every pack is composed identically."""
    adjuncts = adjuncts_for_pack(pack_number)
    return PackPlan(pack_number, PACK_RED_CELLS, PACK_PLASMA, PACK_PLATELET_DOSES,
                    pack_number * PACK_RED_CELLS, pack_number * PACK_PLASMA,
                    pack_number * PACK_PLATELET_DOSES, adjuncts)


def plan_packs(count: int) -> tuple[PackPlan, ...]:
    require_int_range(count, "pack_count", minimum=1, maximum=MAX_PACKS_PLANNED)
    return tuple(plan_pack(number) for number in range(1, count + 1))


def adjunct_schedule(up_to_pack: int) -> tuple[AdjunctDue, ...]:
    """Every adjunct due from activation through ``up_to_pack``, in order."""
    return tuple(due for plan in plan_packs(up_to_pack) for due in plan.adjuncts)
