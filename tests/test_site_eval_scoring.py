"""Site scoring: exact dimension fractions, caps, weakest link."""

from __future__ import annotations

from fractions import Fraction

from conftest import refused
from site_eval_helpers import make_measures
from veinline.site_eval import DIMENSION_WEIGHTS, Recommendation, SiteKind, score_site


def test_riverside_scores_exactly() -> None:
    scores = score_site(make_measures())
    assert scores.access == Fraction(3, 4)
    assert scores.space == Fraction(9, 10)
    assert scores.power == Fraction(9, 10)
    assert scores.parking == Fraction(9, 10)
    assert scores.catchment == Fraction(4, 5)
    assert scores.overall == Fraction(67, 80)
    assert scores.weakest_dimension == "access"
    assert scores.weakest_score == Fraction(3, 4)
    assert scores.dimension("catchment") == Fraction(4, 5)
    assert sum(weight for _, weight in DIMENSION_WEIGHTS) == 1


def test_surplus_is_capped_and_no_backup_halves_power() -> None:
    scores = score_site(make_measures(
        access_minutes=10, space_sqm=400, available_power_kw=90,
        backup_power=False, parking_spaces=80, catchment_population=250_000))
    assert scores.access == scores.space == scores.parking == 1
    assert scores.catchment == 1
    assert scores.power == Fraction(1, 2)  # capped at 1, then halved
    assert scores.weakest_dimension == "power"
    # 1/4 + 1/5 + 1/5*1/2 + 1/10 + 1/4 = 9/10
    assert scores.overall == Fraction(9, 10)


def test_zero_provision_scores_zero_and_ties_keep_published_order() -> None:
    scores = score_site(make_measures(
        available_power_kw=0, parking_spaces=0, catchment_population=0))
    assert scores.power == scores.parking == scores.catchment == 0
    assert scores.weakest_dimension == "power"  # power precedes parking/catchment
    assert scores.overall == Fraction(3, 16) + Fraction(9, 50)


def test_out_of_range_measures_are_refused() -> None:
    refused("access_minutes_out_of_range",
            lambda: score_site(make_measures(access_minutes=0)))
    refused("required_power_kw_out_of_range",
            lambda: score_site(make_measures(required_power_kw=0)))
    refused("donation_stations_out_of_range",
            lambda: score_site(make_measures(donation_stations=0)))
    refused("catchment_population_out_of_range",
            lambda: score_site(make_measures(catchment_population=-1)))


def test_enums_parse_and_rank_order() -> None:
    assert SiteKind.parse("trial") is SiteKind.TRIAL
    assert Recommendation.parse("relocate") is Recommendation.RELOCATE
    assert [item.rank_order for item in Recommendation] == [0, 1, 2]
    refused("unknown_site_kind", lambda: SiteKind.parse("pop-up"))
