"""Iron programme outcomes: adherence, response, effectiveness, cost."""

from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction

from conftest import TODAY, refused
from test_iron_program_domain import ENROLLED, make_enrolment
from veinline.donors import Sex
from veinline.iron_program import (
    AdherenceState,
    DeferralWindow,
    Dispensing,
    FerritinResponse,
    adherence,
    cost_per_donor,
    cost_per_outcome,
    effectiveness,
    evaluate_response,
    validate_dispensing,
)


def dispensing(dispense_id: str, on: date, dispensed: int, taken: int) -> Dispensing:
    return Dispensing(dispense_id, "IP-1", on, dispensed, taken, "nurse-1")


def test_validate_dispensing_window_and_ranges() -> None:
    enrolment = make_enrolment()
    stored = validate_dispensing(dispensing("DSP-1", ENROLLED, 12, 0), enrolment, today=TODAY)
    assert stored.tablets_dispensed == 12
    refused("dispensing_enrolment_mismatch", lambda: validate_dispensing(
        Dispensing("DSP-1", "IP-9", ENROLLED, 12, 0, "nurse-1"), enrolment, today=TODAY))
    refused("future_dispensed_on", lambda: validate_dispensing(
        dispensing("DSP-1", date(2026, 12, 25), 12, 0), enrolment, today=TODAY))
    refused("dispensing_outside_course", lambda: validate_dispensing(
        dispensing("DSP-1", date(2026, 12, 23), 12, 0), enrolment, today=TODAY))
    refused("tablets_dispensed_out_of_range", lambda: validate_dispensing(
        dispensing("DSP-1", ENROLLED, 27, 0), enrolment, today=TODAY))
    refused("tablets_taken_out_of_range", lambda: validate_dispensing(
        dispensing("DSP-1", ENROLLED, 12, -1), enrolment, today=TODAY))


def test_adherence_exact_percent_and_states() -> None:
    enrolment = make_enrolment()  # 3/week from 2026-12-24, 60 days
    packs = [dispensing("DSP-1", ENROLLED, 12, 0),
             dispensing("DSP-2", date(2027, 1, 21), 12, 10)]
    early = adherence(enrolment, packs, on=date(2026, 12, 31))
    assert early.expected_due == 4  # offsets 0, 2, 4, 7
    assert early.state is AdherenceState.INSUFFICIENT_DATA
    assert early.fraction is None and early.percent is None and early.adherent is None
    # By 2027-01-21, 13 doses due (12 in first pack + dose that day);
    # 10 taken is 10/13, below the 4/5 line.
    judged = adherence(enrolment, packs, on=date(2027, 1, 21))
    assert judged.expected_due == 13 and judged.tablets_taken == 10
    assert judged.fraction == Fraction(10, 13)
    assert judged.percent == Fraction(1000, 13)
    assert judged.state is AdherenceState.NON_ADHERENT and judged.adherent is False
    assert judged.tablets_dispensed == 24 and judged.tablets_on_hand == 14
    # Exactly 80% adheres: 20 of the 25 doses due through 2027-02-18.
    exact = adherence(enrolment, [dispensing("DSP-1", ENROLLED, 12, 0),
                                  dispensing("DSP-2", date(2027, 1, 21), 12, 20)],
                      on=date(2027, 2, 18))
    assert exact.expected_due == 25 and exact.fraction == Fraction(4, 5)
    assert exact.percent == 80 and exact.adherent is True


def test_adherence_caps_at_100_and_stops_at_course_end() -> None:
    enrolment = make_enrolment()
    keen = adherence(enrolment, [dispensing("DSP-1", ENROLLED, 12, 12)],
                     on=date(2027, 1, 10))
    assert keen.expected_due == 8 and keen.fraction == 1 and keen.percent == 100
    after = adherence(enrolment, [dispensing("DSP-1", ENROLLED, 12, 12),
                                  dispensing("DSP-2", date(2027, 1, 21), 12, 12),
                                  dispensing("DSP-3", date(2027, 2, 18), 2, 2)],
                      on=date(2027, 6, 1))
    assert after.expected_due == 26 and after.tablets_taken == 26
    assert after.tablets_on_hand == 0 and after.adherent is True


def test_response_categories_and_exact_rate() -> None:
    recovered = evaluate_response(Fraction(25), Fraction(45), Sex.FEMALE,
                                  baseline_on=ENROLLED, followup_on=ENROLLED + timedelta(60))
    assert recovered.response is FerritinResponse.RECOVERED
    assert recovered.delta_ng_ml == 20 and recovered.delta_per_30_days == 10
    assert recovered.response.is_response
    partial = evaluate_response(Fraction(10), Fraction(20), Sex.FEMALE,
                                baseline_on=ENROLLED, followup_on=ENROLLED + timedelta(45))
    assert partial.response is FerritinResponse.PARTIAL_RESPONSE  # +10, still borderline
    assert partial.delta_per_30_days == Fraction(20, 3)
    flat = evaluate_response(Fraction(10), Fraction(19), Sex.FEMALE,
                             baseline_on=ENROLLED, followup_on=ENROLLED + timedelta(45))
    assert flat.response is FerritinResponse.NON_RESPONSE
    assert not flat.response.is_response
    worse = evaluate_response(Fraction(25), Fraction(24), Sex.FEMALE,
                              baseline_on=ENROLLED, followup_on=ENROLLED + timedelta(30))
    assert worse.response is FerritinResponse.WORSENED and worse.delta_ng_ml == -1
    overshoot = evaluate_response(Fraction(25), Fraction(200), Sex.FEMALE,
                                  baseline_on=ENROLLED, followup_on=ENROLLED + timedelta(90))
    assert overshoot.response is FerritinResponse.OVERSHOOT_HIGH
    same_day = evaluate_response(Fraction(25), Fraction(25), Sex.FEMALE,
                                 baseline_on=ENROLLED, followup_on=ENROLLED)
    assert same_day.days_between == 0 and same_day.delta_per_30_days is None
    refused("followup_before_baseline", lambda: evaluate_response(
        Fraction(25), Fraction(30), Sex.FEMALE, baseline_on=ENROLLED,
        followup_on=ENROLLED - timedelta(1)))


def test_effectiveness_exact_deferral_reduction() -> None:
    result = effectiveness(DeferralWindow(40, 10), DeferralWindow(50, 5))
    assert result.baseline_rate == Fraction(1, 4)
    assert result.followup_rate == Fraction(1, 10)
    assert result.absolute_reduction == Fraction(3, 20)
    assert result.relative_reduction == Fraction(3, 5)  # 60% fewer deferrals
    # Baseline rate predicts 12.5 deferrals in 50 presentations; 5 happened.
    assert result.deferrals_avoided == Fraction(15, 2)
    worse = effectiveness(DeferralWindow(40, 4), DeferralWindow(40, 8))
    assert worse.relative_reduction == -1 and worse.deferrals_avoided == -4
    no_baseline = effectiveness(DeferralWindow(0, 0), DeferralWindow(10, 1))
    assert no_baseline.baseline_rate is None and no_baseline.deferrals_avoided is None
    zero_baseline = effectiveness(DeferralWindow(10, 0), DeferralWindow(10, 0))
    assert zero_baseline.relative_reduction is None  # no rate to reduce from
    assert zero_baseline.deferrals_avoided == 0
    refused("baseline_deferrals_out_of_range",
            lambda: effectiveness(DeferralWindow(3, 4), DeferralWindow(3, 1)))


def test_cost_per_donor_and_outcome_exact_minor_units() -> None:
    assert cost_per_donor(10_001, 3) == Fraction(10_001, 3)
    assert cost_per_donor(10_001, 0) is None
    assert cost_per_outcome(9_000, 4) == 2250
    assert cost_per_outcome(9_000, Fraction(15, 2)) == 1200
    assert cost_per_outcome(9_000, 0) is None
    assert cost_per_outcome(9_000, Fraction(-1, 2)) is None
    refused("total_cost_minor_out_of_range", lambda: cost_per_donor(-1, 3))
