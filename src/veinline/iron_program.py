"""Donor iron programme: enrolment, dispensing, adherence, outcomes.

The programme turns ferritin advice into a managed course: a donor
whose stores are deficient or borderline (or adequate-but-low while
donating frequently) is enrolled on iron tablets for a fixed number
of days, dispensed in exact 28-day packs, and followed for adherence,
ferritin response, and whether deferrals actually fall. Every rate
is an exact ``Fraction`` and every cost exact minor units; nothing
here rounds, because a donor sitting on the adherence line must read
the same on every machine.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.ferritin import (
    FREQUENT_DONATIONS_PER_YEAR,
    IronStatus,
    SupplementPlan,
    SupplementPreparation,
    classify_iron,
    require_plausible_ferritin,
    supplement_plan,
    thresholds_for,
)
from veinline.records import Noted
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text

# Tablets leave in four-week packs aligned to enrolment, so the pack
# a donor holds always covers whole weeks of their dose pattern.
PACK_DAYS = 28
# Adherence is judged once at least a week of daily doses is due;
# before that the honest answer is insufficient data, not failure.
ADHERENCE_MIN_EXPECTED = 7
ADHERENT_FROM = Fraction(4, 5)  # 80% of due doses taken
# A ferritin rise of this much without reaching adequate is a partial
# response: real movement, stores not yet rebuilt.
PARTIAL_RESPONSE_NG_ML = Fraction(10)
MAX_COST_MINOR = 10_000_000


@dataclass(frozen=True)
class EnrolmentDecision:
    """Whether one donor may enrol, and the standing plan if so."""

    eligible: bool
    status: IronStatus
    reason_codes: tuple[str, ...]
    plan: SupplementPlan


def assess_enrolment(ferritin_ng_ml: Fraction, sex: Sex, *,
                     donations_last_year: int) -> EnrolmentDecision:
    """Programme criteria, stated once and applied everywhere.

    Deficient and borderline donors enrol outright. An adequate
    donor enrols only when ferritin is low-adequate (within 20 ng/mL
    of the adequate line, the same band the interval rule uses) and
    donation is frequent, because that donor is spending stores
    faster than diet replaces them. High ferritin never enrols: it
    needs investigation, and iron tablets would mask the cause.
    """
    require_plausible_ferritin(ferritin_ng_ml)
    require_int_range(donations_last_year, "donations_last_year", minimum=0, maximum=52)
    status = classify_iron(ferritin_ng_ml, sex)
    plan = supplement_plan(status)
    if status.at_risk:
        return EnrolmentDecision(True, status, (f"ferritin_{status.value}",), plan)
    if status is IronStatus.HIGH:
        return EnrolmentDecision(False, status, ("ferritin_high_investigate",), plan)
    low_adequate = ferritin_ng_ml < thresholds_for(sex).adequate_from + 20
    frequent = donations_last_year >= FREQUENT_DONATIONS_PER_YEAR
    if low_adequate and frequent:
        return EnrolmentDecision(True, status, ("low_adequate_frequent_donor",), plan)
    reasons = tuple(code for code, holds in
                    (("ferritin_adequate_not_low", not low_adequate),
                     ("donation_not_frequent", not frequent)) if holds)
    return EnrolmentDecision(False, status, reasons, plan)


@dataclass(frozen=True)
class ProgrammeEnrolment(Noted):
    """One donor's course of iron tablets, mirroring its table.

    Costs are exact minor units captured at enrolment: the price of
    one tablet and the fixed per-donor programme cost (assays,
    counselling, administration), so later price moves never rewrite
    what a finished course cost.
    """

    enrolment_id: str
    donor_id: str
    enrolled_on: date
    baseline_ferritin_ng_ml: Fraction
    baseline_status: IronStatus
    preparation: SupplementPreparation
    elemental_iron_mg: int
    doses_per_week: int
    duration_days: int
    tablet_cost_minor: int
    programme_cost_minor: int
    actor: str

    @property
    def ends_on(self) -> date:
        return self.enrolled_on + timedelta(days=self.duration_days - 1)

    @property
    def scheduled_tablets(self) -> int:
        return len(dose_dates(self))

    @property
    def planned_cost_minor(self) -> int:
        """Whole-course cost if every scheduled tablet is dispensed."""
        return self.programme_cost_minor + self.scheduled_tablets * self.tablet_cost_minor

    def cost_minor(self, tablets_dispensed: int) -> int:
        """Cost incurred so far for ``tablets_dispensed`` tablets."""
        return self.programme_cost_minor + tablets_dispensed * self.tablet_cost_minor


def validate_enrolment(enrolment: ProgrammeEnrolment, sex: Sex, *,
                       donations_last_year: int, today: date) -> ProgrammeEnrolment:
    """Return a normalised enrolment, refusing incoherent courses.

    The recorded baseline status must be the status the baseline
    value classifies to for this donor, and the donor must meet the
    enrolment criteria; a course for an ineligible donor is refused
    here, not merely flagged, so the table only holds real courses.
    """
    if enrolment.enrolled_on > today:
        reject(f"enrolled_on {enrolment.enrolled_on.isoformat()} is in the future",
               "future_enrolled_on")
    decision = assess_enrolment(enrolment.baseline_ferritin_ng_ml, sex,
                                donations_last_year=donations_last_year)
    if enrolment.baseline_status is not decision.status:
        reject(f"baseline_status {enrolment.baseline_status.value} does not match "
               f"baseline ferritin ({decision.status.value})", "baseline_status_mismatch")
    if not decision.eligible:
        reject(f"donor does not meet iron programme criteria: "
               f"{', '.join(decision.reason_codes)}", "iron_program_not_eligible")
    if not enrolment.preparation.is_iron_salt:
        reject(f"{enrolment.preparation.value} is not a tablet preparation",
               "preparation_not_iron_salt")
    require_int_range(enrolment.elemental_iron_mg, "elemental_iron_mg", minimum=10, maximum=200)
    require_int_range(enrolment.doses_per_week, "doses_per_week", minimum=1, maximum=7)
    require_int_range(enrolment.duration_days, "duration_days", minimum=PACK_DAYS, maximum=180)
    require_int_range(enrolment.tablet_cost_minor, "tablet_cost_minor",
                      minimum=0, maximum=MAX_COST_MINOR)
    require_int_range(enrolment.programme_cost_minor, "programme_cost_minor",
                      minimum=0, maximum=MAX_COST_MINOR)
    return replace(enrolment,
                   enrolment_id=require_identifier(enrolment.enrolment_id, "enrolment_id"),
                   donor_id=require_identifier(enrolment.donor_id, "donor_id"),
                   actor=require_text(enrolment.actor, "actor"),
                   notes=enrolment.notes.strip())


def dose_offsets(doses_per_week: int) -> tuple[int, ...]:
    """Day offsets of doses inside each 7-day block from enrolment.

    Doses spread as evenly as whole days allow: three a week lands
    on offsets 0, 2, 4 (the alternate-day pattern), two on 0 and 3,
    seven on every day. The pattern anchors to the enrolment date,
    not the calendar week, so every donor's schedule is derivable
    from their enrolment alone.
    """
    require_int_range(doses_per_week, "doses_per_week", minimum=1, maximum=7)
    return tuple(index * 7 // doses_per_week for index in range(doses_per_week))


def dose_dates(enrolment: ProgrammeEnrolment) -> tuple[date, ...]:
    """Every scheduled dose date of the course, in order."""
    offsets = dose_offsets(enrolment.doses_per_week)
    return tuple(enrolment.enrolled_on + timedelta(days=block + offset)
                 for block in range(0, enrolment.duration_days, 7) for offset in offsets
                 if block + offset < enrolment.duration_days)


@dataclass(frozen=True)
class DispenseSlot:
    """One pack in the dispensing schedule."""

    due_on: date
    tablets: int
    cumulative_tablets: int


def dispensing_schedule(enrolment: ProgrammeEnrolment) -> tuple[DispenseSlot, ...]:
    """Exact 28-day packs covering the whole course, last pack short.

    Each pack holds exactly the doses due in its 28 days, so a donor
    who takes every dose runs out on the day the next pack is due —
    never before, and with nothing left over at the end.
    """
    doses = dose_dates(enrolment)
    slots: list[DispenseSlot] = []
    start = enrolment.enrolled_on
    while start <= enrolment.ends_on:
        stop = start + timedelta(days=PACK_DAYS)
        tablets = sum(1 for dose in doses if start <= dose < stop)
        cumulative = (slots[-1].cumulative_tablets if slots else 0) + tablets
        slots.append(DispenseSlot(start, tablets, cumulative))
        start = stop
    return tuple(slots)


@dataclass(frozen=True)
class Dispensing(Noted):
    """One pack handed over, and doses taken since the last visit.

    ``tablets_taken`` is the donor's reported count since the
    previous dispensing (or enrolment for the first pack), so
    adherence sums these increments; it is never a running total
    restated each visit, which would double-count on every sum.
    """

    dispense_id: str
    enrolment_id: str
    dispensed_on: date
    tablets_dispensed: int
    tablets_taken: int
    actor: str


def validate_dispensing(dispensing: Dispensing, enrolment: ProgrammeEnrolment, *,
                        today: date) -> Dispensing:
    """Return a normalised dispensing inside the course window."""
    if dispensing.enrolment_id.strip() != enrolment.enrolment_id:
        reject(f"dispensing names enrolment {dispensing.enrolment_id!r}, "
               f"not {enrolment.enrolment_id}", "dispensing_enrolment_mismatch")
    if dispensing.dispensed_on > today:
        reject(f"dispensed_on {dispensing.dispensed_on.isoformat()} is in the future",
               "future_dispensed_on")
    if not enrolment.enrolled_on <= dispensing.dispensed_on <= enrolment.ends_on:
        reject(f"dispensed_on {dispensing.dispensed_on.isoformat()} is outside the course "
               f"{enrolment.enrolled_on.isoformat()}..{enrolment.ends_on.isoformat()}",
               "dispensing_outside_course")
    require_int_range(dispensing.tablets_dispensed, "tablets_dispensed",
                      minimum=1, maximum=enrolment.scheduled_tablets)
    require_int_range(dispensing.tablets_taken, "tablets_taken",
                      minimum=0, maximum=enrolment.scheduled_tablets)
    return replace(dispensing,
                   dispense_id=require_identifier(dispensing.dispense_id, "dispense_id"),
                   enrolment_id=enrolment.enrolment_id,
                   actor=require_text(dispensing.actor, "actor"),
                   notes=dispensing.notes.strip())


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
