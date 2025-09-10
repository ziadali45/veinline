"""Retention cohorts, deferral returns, and targeting rules."""

from datetime import date, timedelta
from fractions import Fraction

from conftest import refused
from test_retention_domain import AS_OF, BORN, episode, history
from veinline import retention as rt


def dated(donor_id: str, first: date, *later: date,
           components: int = 0) -> rt.DonorHistory:
    return rt.DonorHistory(donor_id, BORN, (first, *later), components)


def test_cohort_keys_year_and_quarter() -> None:
    assert rt.cohort_key(date(2024, 1, 1), rt.CohortGrain.YEAR) == "2024"
    quarters = [rt.cohort_key(date(2024, month, 15), rt.CohortGrain.QUARTER)
                for month in (1, 4, 7, 10)]
    assert quarters == ["2024-Q1", "2024-Q2", "2024-Q3", "2024-Q4"]


def test_cohort_curve_exact_rates_and_maturity() -> None:
    members = (
        dated("D-1", date(2024, 1, 10), date(2024, 6, 1), components=4),
        dated("D-2", date(2024, 2, 1), date(2025, 3, 1), components=2),
        dated("D-3", date(2024, 3, 31), components=1),
        dated("D-4", date(2026, 11, 1), date(2026, 12, 1), components=3),
        history("D-5"),
    )
    curves = rt.cohort_curves(members, as_of=AS_OF, grain=rt.CohortGrain.YEAR)
    assert [curve.cohort for curve in curves] == ["2024", "2026"]
    first = curves[0]
    assert (first.donors, first.repeat_donors) == (3, 2)
    assert first.repeat_rate == Fraction(2, 3)
    assert first.mean_donations == Fraction(5, 3)
    assert first.mean_components == Fraction(7, 3)
    points = {point.horizon_days: point for point in first.points}
    assert (points[182].eligible_donors, points[182].retained_donors) == (3, 1)
    assert points[182].rate == Fraction(1, 3)
    assert points[365].rate == Fraction(1, 3)
    assert points[730].rate == Fraction(2, 3)
    assert points[1095].eligible_donors == 0 and points[1095].rate is None
    young = curves[1]
    assert young.repeat_rate == Fraction(1)
    assert all(point.rate is None for point in young.points)


def test_cohort_quarter_grouping_and_same_day_repeat() -> None:
    members = (
        dated("D-1", date(2025, 4, 1), date(2025, 4, 1)),
        dated("D-2", date(2025, 5, 1), date(2025, 9, 1)),
    )
    curves = rt.cohort_curves(members, as_of=AS_OF)
    assert len(curves) == 1 and curves[0].cohort == "2025-Q2"
    point = curves[0].points[0]
    # A same-day second donation is not a return visit; D-2 returned
    # within 182 days, so exactly one of two is retained at 182.
    assert (point.eligible_donors, point.retained_donors) == (2, 1)
    assert rt.cohort_curves((), as_of=AS_OF) == ()


def test_return_after_deferral_exact_rate_and_median() -> None:
    members = (
        history("D-1", episodes=(episode(ended_days_ago=300,
                                         returned_days_ago=290),)),
        history("D-2", episodes=(episode(ended_days_ago=200,
                                         returned_days_ago=180),)),
        history("D-3", episodes=(episode(ended_days_ago=100),)),
        history("D-4", episodes=(episode(ended_days_ago=None),)),
        history("D-5", episodes=(episode(ended_days_ago=-10),)),
    )
    result = rt.return_after_deferral(members, as_of=AS_OF)
    assert (result.ended_deferrals, result.returned) == (3, 2)
    assert result.rate == Fraction(2, 3)
    assert result.median_days_to_return == Fraction(15)
    empty = rt.return_after_deferral((history(),), as_of=AS_OF)
    assert empty.rate is None and empty.median_days_to_return is None
    single = rt.return_after_deferral(members[:1], as_of=AS_OF)
    assert single.median_days_to_return == Fraction(10)


def refusal_for(member: rt.DonorHistory, **kwargs: int) -> str | None:
    judged = rt.assess_donor(member, as_of=AS_OF)
    return rt.target_refusal(member, judged, **kwargs)


def test_target_refusal_order_and_codes() -> None:
    lapsed = history(days_ago=(400,))
    assert refusal_for(lapsed) is None
    assert refusal_for(history(days_ago=(400,), opted_out=True)) == "donor_opted_out"
    assert refusal_for(history(days_ago=(400,), permanently_deferred=True)) \
        == "permanently_deferred"
    deferred = history(days_ago=(400,),
                       deferred_until=AS_OF + timedelta(days=30))
    assert refusal_for(deferred) == "temporarily_deferred"
    ended = history(days_ago=(400,), deferred_until=AS_OF)
    assert refusal_for(ended) is None
    young = rt.DonorHistory("D-2", date(2010, 1, 1),
                            (AS_OF - timedelta(days=400),))
    assert refusal_for(young) == "under_minimum_age"
    retired = history(days_ago=(2000,))
    assert refusal_for(retired) == "retired"
    assert refusal_for(history(days_ago=(10, 400))) == "not_lapsed"
    near = history(days_ago=(366, 700, 1000, 1400, 1800),
                   band=rt.DistanceBand.NEAR)
    assert rt.assess_donor(near, as_of=AS_OF).risk_score == 34
    assert refusal_for(near) == "below_risk_threshold"
    assert refusal_for(near, min_score=34) is None
    refused("min_score_out_of_range", lambda: refusal_for(lapsed, min_score=101))
    other = rt.assess_donor(history("D-9", days_ago=(400,)), as_of=AS_OF)
    refused("assessment_donor_mismatch",
            lambda: rt.target_refusal(lapsed, other))


def test_select_targets_ranking_and_limit() -> None:
    members = (
        history("D-3", days_ago=(400,)),
        history("D-1", days_ago=(800,), band=rt.DistanceBand.FAR),
        history("D-2", days_ago=(800,)),
        history("D-4", days_ago=(10, 400)),
        history("D-5", days_ago=(900,), opted_out=True),
    )
    chosen = rt.select_targets(members, as_of=AS_OF)
    assert [item.donor_id for item in chosen] == ["D-1", "D-2", "D-3"]
    assert [item.risk_score for item in chosen] == [70, 65, 57]
    limited = rt.select_targets(members, as_of=AS_OF, limit=2)
    assert [item.donor_id for item in limited] == ["D-1", "D-2"]
    refused("limit_out_of_range",
            lambda: rt.select_targets(members, as_of=AS_OF, limit=0))
