"""Retention domain: lifecycle boundaries and exact lapse factors."""

from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import refused
from retention_helpers import AS_OF
from veinline import retention as rt

BORN = date(1990, 4, 2)


def history(donor_id: str = "D-1", *, days_ago: tuple[int, ...] = (),
            components: int = 0, band: rt.DistanceBand = rt.DistanceBand.UNKNOWN,
            episodes: tuple[rt.DeferralEpisode, ...] = (),
            **flags: object) -> rt.DonorHistory:
    dates = tuple(sorted(AS_OF - timedelta(days=days) for days in days_ago))
    return rt.DonorHistory(donor_id, BORN, dates, components, episodes, band,
                           **flags)  # type: ignore[arg-type]


def episode(*, ended_days_ago: int | None, returned_days_ago: int | None = None,
            recorded_days_ago: int = 400) -> rt.DeferralEpisode:
    def shift(days: int | None) -> date | None:
        return None if days is None else AS_OF - timedelta(days=days)
    return rt.DeferralEpisode(AS_OF - timedelta(days=recorded_days_ago),
                              shift(ended_days_ago), shift(returned_days_ago))


@pytest.mark.parametrize(("days_ago", "state"), [
    ((), rt.LifecycleState.NEW), ((10,), rt.LifecycleState.NEW),
    ((365,), rt.LifecycleState.NEW), ((366,), rt.LifecycleState.LAPSED),
    ((10, 400), rt.LifecycleState.REGULAR),
    ((365, 700), rt.LifecycleState.REGULAR),
    ((366, 700), rt.LifecycleState.LAPSED),
    ((1824, 2000), rt.LifecycleState.LAPSED),
    ((1825, 2000), rt.LifecycleState.RETIRED),
])
def test_lifecycle_boundaries(days_ago: tuple[int, ...],
                              state: rt.LifecycleState) -> None:
    assert rt.lifecycle_state(history(days_ago=days_ago), as_of=AS_OF) is state


def test_retired_by_permanent_deferral_and_age() -> None:
    recent = history(days_ago=(10,), permanently_deferred=True)
    assert rt.lifecycle_state(recent, as_of=AS_OF) is rt.LifecycleState.RETIRED
    older = rt.DonorHistory("D-9", date(1960, 12, 24), (date(2026, 12, 1),))
    assert rt.lifecycle_state(older, as_of=AS_OF) is rt.LifecycleState.RETIRED
    sixty_five = rt.DonorHistory("D-8", date(1961, 12, 24), (date(2026, 12, 1),))
    assert rt.lifecycle_state(sixty_five, as_of=AS_OF) is rt.LifecycleState.NEW


@pytest.mark.parametrize(("recency", "points"), [
    (0, 0), (84, 0), (85, 10), (182, 10), (183, 20), (365, 20),
    (366, 30), (730, 30), (731, 38), (1824, 38), (1825, 40),
])
def test_recency_factor_table(recency: int, points: int) -> None:
    factors = rt.risk_factors(history(days_ago=(recency,)), as_of=AS_OF)
    assert factors.recency == points


@pytest.mark.parametrize(("donations", "points"), [
    (0, 25), (1, 20), (2, 14), (3, 8), (4, 8), (5, 4), (9, 4), (10, 0),
])
def test_frequency_factor_table(donations: int, points: int) -> None:
    days = tuple(30 + index for index in range(donations))
    assert rt.risk_factors(history(days_ago=days), as_of=AS_OF).frequency == points


def test_deferral_and_distance_factors_exact() -> None:
    returned = (episode(ended_days_ago=300, returned_days_ago=290),)
    unreturned = (episode(ended_days_ago=300),)
    two = (*unreturned, episode(ended_days_ago=200, recorded_days_ago=500))
    three = (*two, episode(ended_days_ago=100, recorded_days_ago=600))
    cases = (((), 0), (returned, 3), (unreturned, 8), (two, 14), (three, 20))
    for episodes, points in cases:
        judged = history(days_ago=(10,), episodes=episodes)
        assert rt.risk_factors(judged, as_of=AS_OF).deferral == points
    permanent = history(days_ago=(10,), permanently_deferred=True)
    assert rt.risk_factors(permanent, as_of=AS_OF).deferral == 8
    for band, points in ((rt.DistanceBand.NEAR, 0), (rt.DistanceBand.MODERATE, 6),
                         (rt.DistanceBand.FAR, 12), (rt.DistanceBand.UNKNOWN, 7)):
        assert rt.risk_factors(history(band=band), as_of=AS_OF).distance == points


def test_assessment_score_band_and_reasons() -> None:
    lapsed = history(days_ago=(400, 800), components=5, band=rt.DistanceBand.FAR,
                     episodes=(episode(ended_days_ago=300),))
    judged = rt.assess_donor(lapsed, as_of=AS_OF)
    assert judged.factors == rt.RiskFactors(30, 14, 8, 12)
    assert judged.risk_score == 64 and judged.risk_band is rt.RiskBand.HIGH
    assert judged.recency_days == 400 and judged.deferral_count == 1
    assert judged.reason_codes == ("lapsed_over_a_year", "deferral_history",
                                   "far_distance")
    never = rt.assess_donor(history(opted_out=True), as_of=AS_OF)
    assert never.factors == rt.RiskFactors(25, 25, 0, 7)
    assert never.recency_days is None
    assert never.reason_codes == ("never_donated", "opted_out")
    quiet = rt.assess_donor(history(days_ago=(200,)), as_of=AS_OF)
    assert quiet.reason_codes == ("first_time_donor", "going_quiet")


@pytest.mark.parametrize(("score", "band"), [
    (0, rt.RiskBand.LOW), (24, rt.RiskBand.LOW), (25, rt.RiskBand.MODERATE),
    (49, rt.RiskBand.MODERATE), (50, rt.RiskBand.HIGH),
    (74, rt.RiskBand.HIGH), (75, rt.RiskBand.CRITICAL),
    (100, rt.RiskBand.CRITICAL),
])
def test_risk_band_boundaries(score: int, band: rt.RiskBand) -> None:
    assert rt.RiskBand.for_score(score) is band


def test_lifetime_value_exact_fractions_and_tiers() -> None:
    given = history(days_ago=(0, 365, 730), components=7)
    value = rt.lifetime_value(given, as_of=AS_OF)
    assert (value.donations, value.components, value.tenure_days) == (3, 7, 730)
    assert value.components_per_donation == Fraction(7, 3)
    assert value.donations_per_year == Fraction(3, 2)
    assert value.tier == "emerging"
    empty = rt.lifetime_value(history(), as_of=AS_OF)
    assert empty.components_per_donation is None
    assert empty.donations_per_year is None and empty.tier == "none"
    same_day = rt.lifetime_value(history(days_ago=(0,)), as_of=AS_OF)
    assert same_day.donations_per_year is None
    for donations, tier in ((5, "established"), (20, "milestone"), (50, "champion")):
        many = history(days_ago=tuple(range(donations)))
        assert rt.lifetime_value(many, as_of=AS_OF).tier == tier


def test_history_validation_refusals() -> None:
    unordered = rt.DonorHistory("D-1", BORN, (AS_OF, AS_OF - timedelta(days=1)))
    refused("donation_dates_unordered",
            lambda: rt.validate_history(unordered, as_of=AS_OF))
    future = history(days_ago=(-1,))
    refused("future_donation", lambda: rt.validate_history(future, as_of=AS_OF))
    unborn = rt.DonorHistory("D-1", AS_OF + timedelta(days=1))
    refused("future_date_of_birth", lambda: rt.validate_history(unborn, as_of=AS_OF))
    refused("component_count_out_of_range",
            lambda: rt.validate_history(history(components=-1), as_of=AS_OF))
    bad_return = history(episodes=(episode(ended_days_ago=100,
                                           returned_days_ago=200),))
    refused("return_before_deferral_end",
            lambda: rt.validate_history(bad_return, as_of=AS_OF))
    open_return = history(episodes=(episode(ended_days_ago=None,
                                            returned_days_ago=10),))
    refused("return_before_deferral_end",
            lambda: rt.validate_history(open_return, as_of=AS_OF))
    backwards = rt.DeferralEpisode(AS_OF, AS_OF - timedelta(days=1))
    refused("deferral_ends_before_recorded",
            lambda: rt.validate_history(history(episodes=(backwards,)), as_of=AS_OF))
    late = rt.DeferralEpisode(AS_OF + timedelta(days=1))
    refused("future_deferral",
            lambda: rt.validate_history(history(episodes=(late,)), as_of=AS_OF))


def test_record_validators() -> None:
    moment = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)
    profile = rt.DistanceProfile(" D-1 ", rt.DistanceBand.FAR, moment, " nurse-1 ")
    assert rt.validate_profile(profile).donor_id == "D-1"
    unknown = rt.DistanceProfile("D-1", rt.DistanceBand.UNKNOWN, moment, "nurse-1")
    refused("unknown_distance_band", lambda: rt.validate_profile(unknown))
    judged = rt.assess_donor(history(days_ago=(400,)), as_of=AS_OF)
    snapshot = rt.snapshot_from(judged, snapshot_id="SNAP-1", actor="nurse-1",
                                created_at=moment)
    assert snapshot.risk_score == 57 and snapshot.risk_band is rt.RiskBand.HIGH
    wrong = rt.RetentionSnapshot(
        "SNAP-2", "D-1", AS_OF, rt.LifecycleState.LAPSED, 1, 30, 20, 0, 7,
        rt.DistanceBand.UNKNOWN, 1, 0, AS_OF - timedelta(days=400),
        AS_OF - timedelta(days=400), 0, "nurse-1", moment)
    refused("snapshot_score_mismatch", lambda: rt.validate_snapshot(wrong))
    dateless = rt.RetentionSnapshot(
        "SNAP-3", "D-1", AS_OF, rt.LifecycleState.NEW, 57, 25, 25, 0, 7,
        rt.DistanceBand.UNKNOWN, 1, 0, None, None, 0, "nurse-1", moment)
    refused("snapshot_dates_mismatch", lambda: rt.validate_snapshot(dateless))
    campaign = rt.ReactivationCampaign("RC-1", " Winter ", AS_OF, 50, 10, 2,
                                       "nurse-1", moment)
    assert rt.validate_campaign(campaign).name == "Winter"
    over = rt.ReactivationCampaign("RC-1", "Winter", AS_OF, 50, 1, 2,
                                   "nurse-1", moment)
    refused("target_count_out_of_range", lambda: rt.validate_campaign(over))
    target = rt.CampaignTarget("RC-1", "D-1", 1, 57, rt.LifecycleState.LAPSED,
                               ("lapsed_over_a_year",), "SNAP-1")
    assert rt.validate_target(target).target_rank == 1
    regular = rt.CampaignTarget("RC-1", "D-1", 1, 57, rt.LifecycleState.REGULAR,
                                (), "SNAP-1")
    refused("target_not_lapsed", lambda: rt.validate_target(regular))
