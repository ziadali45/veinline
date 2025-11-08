"""Donor-safety exact rates, risk shares, completion, and trend."""

from dataclasses import replace
from datetime import timedelta
from fractions import Fraction

from test_donor_safety_domain import NOW, make_event, make_follow_up
from veinline import donor_safety as ds


def test_exact_rates_by_type_site_experience() -> None:
    events = (
        make_event("EV-1"),
        make_event("EV-2", evidence=("loss_of_consciousness",)),
        make_event("EV-3", event_type=ds.DonorEventType.HAEMATOMA,
                   evidence=("imaging_confirmed",), onset_minutes=120,
                   site_name="Giza site", experience=ds.DonorExperience.REPEAT),
        make_event("EV-4", event_type=ds.DonorEventType.NERVE_INJURY,
                   evidence=("persistent_deficit",), onset_minutes=1440,
                   site_name="Giza site", experience=ds.DonorExperience.REPEAT),
    )
    assert ds.rate_per_10000(3, 700) == Fraction(300, 7)
    assert ds.rate_per_10000(1, 0) is None
    by_type = {cell.key: cell for cell in ds.rates_by_type(events, 700)}
    assert by_type["vasovagal"].rate == Fraction(200, 7)
    assert by_type["haematoma"].rate == Fraction(100, 7)
    assert by_type["nerve_injury"].severe_events == 1
    assert by_type["allergic"].events == 0
    assert by_type["allergic"].rate == Fraction(0)
    assert ds.alert_types(tuple(by_type.values())) == ("nerve_injury",)
    by_site = {cell.key: cell for cell in
               ds.rates_by_site(events, {"Cairo centre": 400, "Giza site": 300,
                                         "Quiet site": 50})}
    assert by_site["Cairo centre"].rate == Fraction(50)
    assert by_site["Giza site"].rate == Fraction(200, 3)
    assert by_site["Quiet site"].rate == Fraction(0)
    by_experience = {cell.key: cell for cell in ds.rates_by_experience(
        events, {"first_time": 200, "repeat": 500})}
    assert by_experience["first_time"].rate == Fraction(100)
    assert by_experience["repeat"].rate == Fraction(40)


def test_risk_factor_shares_exact() -> None:
    events = (
        make_event("EV-1", risk_factors=("young_donor", "fasting")),
        make_event("EV-2", evidence=("hospitalisation",),
                   risk_factors=("young_donor",)),
        make_event("EV-3", event_type=ds.DonorEventType.HAEMATOMA,
                   evidence=("imaging_confirmed",), onset_minutes=60,
                   risk_factors=("needle_repositioning",)),
    )
    cells = {cell.factor: cell for cell in ds.risk_factor_cells(events)}
    assert cells["young_donor"].share_of_events == Fraction(2, 3)
    assert cells["young_donor"].share_of_severe == Fraction(1)
    assert cells["fasting"].share_of_severe == Fraction(0)
    assert ds.risk_factor_cells(()) == ()


def test_follow_up_completion_exact() -> None:
    first, second, third = (make_event(f"EV-{n}") for n in (1, 2, 3))
    pairs = (
        (first, ds.follow_up_state(first, (make_follow_up(
            ds.FollowUpOutcome.RESOLVED, days=1),), now=NOW + timedelta(days=10))),
        (second, ds.follow_up_state(second, (replace(
            make_follow_up(ds.FollowUpOutcome.RESOLVED, days=4),
            event_id="EV-2"),), now=NOW + timedelta(days=10))),
        (third, ds.follow_up_state(third, (), now=NOW + timedelta(days=10))),
    )
    completion = ds.follow_up_completion(pairs, now=NOW + timedelta(days=10))
    assert (completion.due_events, completion.completed) == (3, 2)
    assert completion.completion == Fraction(2, 3)
    assert completion.on_time == Fraction(1, 2)
    assert completion.overdue == 1
    assert completion.mean_days_to_complete == Fraction(5, 2)


def test_trend_exact_slope_and_verdicts() -> None:
    rising = ds.assess_trend(tuple(
        ds.period_rate(label, events, 10000)
        for label, events in (("2026-10", 10), ("2026-11", 20), ("2026-12", 30))))
    assert rising.slope_per_period == Fraction(10)
    assert rising.mean_rate == Fraction(20)
    assert rising.relative_slope == Fraction(1, 2)
    assert rising.verdict == "rising"
    stable = ds.assess_trend((ds.period_rate("a", 20, 10000),
                              ds.period_rate("b", 21, 10000),
                              ds.period_rate("c", 20, 10000)))
    assert stable.verdict == "stable"
    falling = ds.assess_trend((ds.period_rate("a", 30, 10000),
                               ds.period_rate("b", 20, 10000),
                               ds.period_rate("c", 10, 10000)))
    assert falling.verdict == "falling"
    assert falling.slope_per_period == Fraction(-10)
    thin = ds.assess_trend((ds.period_rate("a", 1, 0),))
    assert thin.verdict == "insufficient_data"
    assert thin.slope_per_period is None
    quiet = ds.assess_trend((ds.period_rate("a", 0, 10000),
                             ds.period_rate("b", 0, 10000)))
    assert quiet.verdict == "stable" and quiet.mean_rate == Fraction(0)


def test_period_comparison_signal_needs_volume() -> None:
    signal = ds.compare_periods(ds.period_rate("current", 30, 10000),
                                ds.period_rate("prior", 10, 10000))
    assert signal.ratio == Fraction(3)
    assert signal.difference_per_10000 == Fraction(20)
    assert signal.signal
    small = ds.compare_periods(ds.period_rate("current", 2, 10000),
                               ds.period_rate("prior", 1, 10000))
    assert small.ratio == Fraction(2) and not small.signal
    no_base = ds.compare_periods(ds.period_rate("current", 5, 10000),
                                 ds.period_rate("prior", 0, 10000))
    assert no_base.ratio is None and not no_base.signal
