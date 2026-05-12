"""Yield history and cost: exact per-session and minor-unit figures."""

from __future__ import annotations

from fractions import Fraction

from conftest import refused
from site_eval_helpers import make_evaluation, make_measures
from veinline.site_eval import assess_site


def test_riverside_yield_and_cost_exactly() -> None:
    result = assess_site(make_evaluation())
    assert result.scores.overall == Fraction(67, 80)
    assert result.attendees_per_session == 60
    assert result.donations_per_session == 50
    assert result.usable_per_session == 45
    assert (result.usable_rate, result.conversion_rate) == (
        Fraction(9, 10), Fraction(5, 6))
    assert result.usable_per_attendee == Fraction(3, 4)
    assert result.yield_vs_target == Fraction(10, 9)
    assert result.cost_per_attendee_minor == 1_250
    assert result.cost_per_donation_minor == 1_500
    assert result.cost_per_usable_minor == Fraction(5_000, 3)
    assert result.cost_per_session_minor == 75_000
    assert result.cost_vs_ceiling == Fraction(15, 16)
    assert result.projected_donations_per_year == 2_400
    assert result.projected_usable_per_year == 2_160
    assert result.projected_cost_per_year_minor == 3_600_000
    assert result.catchment_penetration == Fraction(3, 400)
    assert result.donations_per_1000_catchment == Fraction(15, 2)
    assert result.space_per_station_sqm == 18
    assert result.parking_per_station == Fraction(18, 5)
    assert result.access_excess_minutes == 10
    assert result.space_headroom_sqm == -20
    assert result.power_headroom_kw == -5
    assert result.parking_headroom_spaces == -4
    assert result.catchment_gap_population == 20_000


def test_zero_history_has_no_rates_not_fabricated_zeros() -> None:
    result = assess_site(make_evaluation(
        sessions_held=2, attendees=0, donations=0, usable_units=0,
        total_cost_minor=50_000,
        measures=make_measures(catchment_population=0)))
    assert result.donations_per_session == 0
    assert result.conversion_rate is None and result.usable_rate is None
    assert result.cost_per_donation_minor is None
    assert result.cost_per_usable_minor is None
    assert result.cost_vs_ceiling is None
    assert result.catchment_penetration is None
    assert result.cost_per_session_minor == 25_000
    assert result.projected_cost_per_year_minor == 1_200_000


def test_incoherent_history_is_refused() -> None:
    refused("donations_exceed_attendees",
            lambda: assess_site(make_evaluation(donations=721)))
    refused("usable_exceeds_donations",
            lambda: assess_site(make_evaluation(usable_units=601)))
    refused("sessions_held_out_of_range",
            lambda: assess_site(make_evaluation(sessions_held=0)))
    refused("implausible_min_overall_score",
            lambda: assess_site(make_evaluation(min_overall_score=Fraction(0))))
    refused("min_overall_score_not_exact",
            lambda: assess_site(make_evaluation(min_overall_score=0.6)))  # type: ignore[arg-type]
    refused("blank_site_name", lambda: assess_site(make_evaluation(site_name="  ")))
