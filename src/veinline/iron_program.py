"""Iron programme adherence, response, and effectiveness.

Enrolment and dispensing live in veinline.iron_enrolment and are
re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.ferritin import (
    IronStatus,
    classify_iron,
    require_plausible_ferritin,
)
from veinline.iron_enrolment import (
    MAX_COST_MINOR,
    PACK_DAYS,
    DispenseSlot,
    Dispensing,
    EnrolmentDecision,
    ProgrammeEnrolment,
    assess_enrolment,
    dispensing_schedule,
    dose_dates,
    dose_offsets,
    validate_dispensing,
    validate_enrolment,
)
from veinline.validation import ParseableEnum, require_int_range

__all__ = [
    "ADHERENCE_MIN_EXPECTED",
    "ADHERENT_FROM",
    "MAX_COST_MINOR",
    "PACK_DAYS",
    "PARTIAL_RESPONSE_NG_ML",
    "Adherence",
    "AdherenceState",
    "DeferralWindow",
    "DispenseSlot",
    "Dispensing",
    "EnrolmentDecision",
    "FerritinResponse",
    "ProgrammeEffectiveness",
    "ProgrammeEnrolment",
    "ResponseEvaluation",
    "adherence",
    "assess_enrolment",
    "cost_per_donor",
    "cost_per_outcome",
    "dispensing_schedule",
    "dose_dates",
    "dose_offsets",
    "effectiveness",
    "evaluate_response",
    "validate_dispensing",
    "validate_enrolment",
]

# Adherence is judged once at least a week of daily doses is due;
# before that the honest answer is insufficient data, not failure.
ADHERENCE_MIN_EXPECTED = 7
ADHERENT_FROM = Fraction(4, 5)  # 80% of due doses taken
# A ferritin rise of this much without reaching adequate is a partial
# response: real movement, stores not yet rebuilt.
PARTIAL_RESPONSE_NG_ML = Fraction(10)

class AdherenceState(ParseableEnum):
    INSUFFICIENT_DATA = "insufficient_data"
    ADHERENT = "adherent"
    NON_ADHERENT = "non_adherent"


@dataclass(frozen=True)
class Adherence:
    """Doses due, taken, and held as of one date, exact throughout."""

    as_of: date
    expected_due: int
    tablets_taken: int
    tablets_dispensed: int
    fraction: Fraction | None
    state: AdherenceState

    @property
    def percent(self) -> Fraction | None:
        """Exact adherence percent: 4/5 taken reads as exactly 80."""
        return None if self.fraction is None else self.fraction * 100

    @property
    def tablets_on_hand(self) -> int:
        return self.tablets_dispensed - self.tablets_taken

    @property
    def adherent(self) -> bool | None:
        if self.state is AdherenceState.INSUFFICIENT_DATA:
            return None
        return self.state is AdherenceState.ADHERENT


def adherence(enrolment: ProgrammeEnrolment,
              dispensings: tuple[Dispensing, ...] | list[Dispensing], *,
              on: date) -> Adherence:
    """Adherence as of ``on``: taken over doses due by that date.

    Doses due stop accumulating at the course end, and dispensing
    after ``on`` does not count toward it, so a historical summary
    replays exactly. Taking doses early cannot push adherence past
    100%: the fraction caps at 1 while the taken count stays honest.
    """
    horizon = min(on, enrolment.ends_on)
    expected = sum(1 for dose in dose_dates(enrolment) if dose <= horizon)
    counted = [item for item in dispensings if item.dispensed_on <= on]
    taken = sum(item.tablets_taken for item in counted)
    dispensed = sum(item.tablets_dispensed for item in counted)
    if expected < ADHERENCE_MIN_EXPECTED:
        return Adherence(on, expected, taken, dispensed, None,
                         AdherenceState.INSUFFICIENT_DATA)
    fraction = min(Fraction(1), Fraction(taken, expected))
    state = (AdherenceState.ADHERENT if fraction >= ADHERENT_FROM
             else AdherenceState.NON_ADHERENT)
    return Adherence(on, expected, taken, dispensed, fraction, state)


class FerritinResponse(ParseableEnum):
    RECOVERED = "recovered"
    PARTIAL_RESPONSE = "partial_response"
    NON_RESPONSE = "non_response"
    WORSENED = "worsened"
    OVERSHOOT_HIGH = "overshoot_high"

    @property
    def is_response(self) -> bool:
        return self in (FerritinResponse.RECOVERED, FerritinResponse.PARTIAL_RESPONSE)


@dataclass(frozen=True)
class ResponseEvaluation:
    """Baseline against follow-up ferritin, exact delta and rate."""

    baseline_ng_ml: Fraction
    followup_ng_ml: Fraction
    baseline_status: IronStatus
    followup_status: IronStatus
    delta_ng_ml: Fraction
    days_between: int
    delta_per_30_days: Fraction | None
    response: FerritinResponse


def evaluate_response(baseline_ng_ml: Fraction, followup_ng_ml: Fraction, sex: Sex, *,
                      baseline_on: date, followup_on: date) -> ResponseEvaluation:
    """Judge one follow-up ferritin against the enrolment baseline.

    Adequate is recovered and high is overshoot, whatever the delta;
    still at risk, a rise of at least 10 ng/mL is a partial response,
    any fall is worsened, and the rest is non-response. The 30-day
    rate is exact and absent only for a same-day pair, where no rate
    exists to state.
    """
    require_plausible_ferritin(baseline_ng_ml)
    require_plausible_ferritin(followup_ng_ml)
    if followup_on < baseline_on:
        reject(f"followup_on {followup_on.isoformat()} precedes baseline "
               f"{baseline_on.isoformat()}", "followup_before_baseline")
    followup_status = classify_iron(followup_ng_ml, sex)
    delta = followup_ng_ml - baseline_ng_ml
    if followup_status is IronStatus.HIGH:
        response = FerritinResponse.OVERSHOOT_HIGH
    elif followup_status is IronStatus.ADEQUATE:
        response = FerritinResponse.RECOVERED
    elif delta < 0:
        response = FerritinResponse.WORSENED
    elif delta >= PARTIAL_RESPONSE_NG_ML:
        response = FerritinResponse.PARTIAL_RESPONSE
    else:
        response = FerritinResponse.NON_RESPONSE
    days = (followup_on - baseline_on).days
    rate = None if days == 0 else delta * 30 / days
    return ResponseEvaluation(baseline_ng_ml, followup_ng_ml,
                              classify_iron(baseline_ng_ml, sex), followup_status,
                              delta, days, rate, response)


@dataclass(frozen=True)
class DeferralWindow:
    """Presentations and deferrals in one observation window."""

    presentations: int
    deferrals: int

    @property
    def deferral_rate(self) -> Fraction | None:
        if not self.presentations:
            return None
        return Fraction(self.deferrals, self.presentations)


def _validate_window(window: DeferralWindow, field: str) -> None:
    require_int_range(window.presentations, f"{field}_presentations",
                      minimum=0, maximum=1_000_000)
    require_int_range(window.deferrals, f"{field}_deferrals",
                      minimum=0, maximum=window.presentations)


@dataclass(frozen=True)
class ProgrammeEffectiveness:
    """Deferral-rate movement from baseline window to follow-up.

    ``deferrals_avoided`` is the exact expectation gap: deferrals
    the baseline rate predicts for the follow-up presentations,
    minus those that happened. It is fractional because it is an
    expectation, and negative when deferrals rose.
    """

    baseline: DeferralWindow
    followup: DeferralWindow
    baseline_rate: Fraction | None
    followup_rate: Fraction | None
    absolute_reduction: Fraction | None
    relative_reduction: Fraction | None
    deferrals_avoided: Fraction | None


def effectiveness(baseline: DeferralWindow, followup: DeferralWindow) -> ProgrammeEffectiveness:
    """Exact deferral reduction; absent rates stay absent, not zero."""
    _validate_window(baseline, "baseline")
    _validate_window(followup, "followup")
    base_rate, follow_rate = baseline.deferral_rate, followup.deferral_rate
    if base_rate is None or follow_rate is None:
        return ProgrammeEffectiveness(baseline, followup, base_rate, follow_rate,
                                      None, None, None)
    absolute = base_rate - follow_rate
    relative = None if base_rate == 0 else absolute / base_rate
    avoided = base_rate * followup.presentations - followup.deferrals
    return ProgrammeEffectiveness(baseline, followup, base_rate, follow_rate,
                                  absolute, relative, avoided)


def cost_per_donor(total_cost_minor: int, donors: int) -> Fraction | None:
    """Exact minor units per donor; absent when nobody enrolled."""
    require_int_range(total_cost_minor, "total_cost_minor", minimum=0,
                      maximum=MAX_COST_MINOR * 1000)
    require_int_range(donors, "donors", minimum=0, maximum=1_000_000)
    return None if not donors else Fraction(total_cost_minor, donors)


def cost_per_outcome(total_cost_minor: int,
                     outcomes: Fraction | int) -> Fraction | None:
    """Exact minor units per responder or deferral avoided.

    A non-positive outcome count has no cost per outcome — dividing
    by zero avoided deferrals would invent a price for nothing.
    """
    require_int_range(total_cost_minor, "total_cost_minor", minimum=0,
                      maximum=MAX_COST_MINOR * 1000)
    if outcomes <= 0:
        return None
    return Fraction(total_cost_minor) / Fraction(outcomes)
