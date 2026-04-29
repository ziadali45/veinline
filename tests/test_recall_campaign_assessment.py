"""Exact funnel conversion, cost, pacing, projection, stop rules."""

from __future__ import annotations

from fractions import Fraction

import pytest

from conftest import refused
from recall_campaign_helpers import make_campaign, make_outcome
from veinline.recall_campaigns import assess, validate_outcome


def test_day_one_funnel_cost_and_pacing_exact() -> None:
    result = assess(make_campaign(), (make_outcome(),))
    assert (result.contacted, result.responses, result.bookings) == (250, 75, 50)
    assert (result.donations, result.usable_units, result.spend_minor) == (40, 36, 6000)
    assert result.response_rate == Fraction(3, 10)
    assert result.booking_rate == Fraction(2, 3)
    assert result.donation_rate == Fraction(4, 5)
    assert result.usable_rate == Fraction(9, 10)
    assert result.overall_rate == Fraction(18, 125)
    assert result.target_progress == Fraction(9, 20)
    assert (result.remaining_units, result.remaining_contacts) == (44, 750)
    assert result.remaining_days == 13
    assert result.required_usable_per_day == Fraction(44, 13)
    assert result.bookings_per_day == 50
    assert result.capacity_utilisation == Fraction(5, 4)
    assert result.capacity_headroom_per_day == -10
    assert result.planned_contacts_per_day == Fraction(500, 7)
    assert result.pace_feasible is True
    assert result.projected_usable == 144
    assert result.contacts_needed_for_target == 306  # ceil(44 / (18/125))
    assert result.days_to_target == 2  # ceil(44/36)
    assert result.cost_per_contact_minor == 24
    assert result.cost_per_response_minor == 80
    assert result.cost_per_booking_minor == 120
    assert result.cost_per_donation_minor == 150
    assert result.cost_per_usable_minor == Fraction(500, 3)
    assert result.budget_used == Fraction(1, 5)
    assert result.budget_remaining_minor == 24_000
    assert result.below_target is True
    assert result.stop_reasons == ("capacity_overrun",)
    assert result.should_stop is True


def test_no_outcomes_rates_are_none_and_pace_judged() -> None:
    result = assess(make_campaign(), ())
    assert result.response_rate is None and result.overall_rate is None
    assert result.projected_usable is None and result.contacts_needed_for_target is None
    assert result.days_to_target is None and result.cost_per_usable_minor is None
    assert result.required_usable_per_day == Fraction(40, 7)
    assert result.pace_feasible is True and result.stop_reasons == ()
    tight = assess(make_campaign(daily_booking_capacity=5), ())
    assert tight.pace_feasible is False  # 40/7 usable/day > 5 bookings/day


def test_target_met_stops_and_clears_below() -> None:
    outcome = make_outcome(day_index=5, contacted=600, responses=300, bookings=200,
                           donations=100, usable_units=80, spend_minor=20_000)
    result = assess(make_campaign(), (outcome,))
    assert result.below_target is False and result.stop_reasons == ("target_met",)
    assert result.remaining_units == 0 and result.contacts_needed_for_target == 0
    assert result.days_to_target == 0 and result.pace_feasible is True


@pytest.mark.parametrize(("changes", "reason"), [
    ({"spend_minor": 30_000}, "budget_exhausted"),
    ({"responses": 40, "bookings": 30, "donations": 20, "usable_units": 10},
     "response_below_floor"),
    ({"spend_minor": 18_001}, "cost_per_usable_above_ceiling"),
    ({"contacted": 1000}, "segment_exhausted"),
    ({"day_index": 14}, "duration_elapsed"),
])
def test_each_stop_rule_fires(changes: dict[str, object], reason: str) -> None:
    result = assess(make_campaign(), (make_outcome(**changes),))
    assert reason in result.stop_reasons


def test_response_floor_not_armed_before_quarter_segment() -> None:
    quiet = make_outcome(contacted=100, responses=5, bookings=4, donations=3,
                         usable_units=2, spend_minor=100)
    assert "response_below_floor" not in assess(make_campaign(), (quiet,)).stop_reasons


def test_outcome_and_assessment_refusals() -> None:
    refused("funnel_widens", lambda: validate_outcome(make_outcome(bookings=76)))
    campaign = make_campaign()
    refused("duplicate_outcome_day", lambda: assess(
        campaign, (make_outcome(), make_outcome("OUT-2"))))
    refused("outcome_past_duration", lambda: assess(
        campaign, (make_outcome(day_index=15),)))
    refused("outcome_campaign_mismatch", lambda: assess(
        campaign, (make_outcome(campaign_id="RC-9"),)))
    refused("contacted_exceeds_segment", lambda: assess(
        campaign, (make_outcome(contacted=1001, responses=75),)))
