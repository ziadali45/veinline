"""Recommendation, trial verdict, and ranking: exact published rules."""

from __future__ import annotations

from fractions import Fraction

from conftest import refused
from site_eval_helpers import make_evaluation, make_measures
from veinline.site_eval import Recommendation, SiteKind, assess_site, rank_sites


def _relocate(evaluation_id: str = "SE-1", **changes: object):  # type: ignore[no-untyped-def]
    """Access 1/2, parking 1/2, yield 30/45, cost 2000 over ceiling."""
    base: dict[str, object] = {
        "measures": make_measures(access_minutes=60, space_sqm=160,
                                  available_power_kw=50, parking_spaces=20,
                                  catchment_population=60_000),
        "sessions_held": 10, "attendees": 400, "donations": 300,
        "usable_units": 270, "total_cost_minor": 600_000}
    return make_evaluation(evaluation_id, **{**base, **changes})


def _drop(evaluation_id: str = "SE-1", **changes: object):  # type: ignore[no-untyped-def]
    """Power 1/5, space 2/5, overall 91/300, yield 10/45, cost 5000."""
    base: dict[str, object] = {
        "measures": make_measures(access_minutes=90, space_sqm=80,
                                  available_power_kw=20, backup_power=False,
                                  parking_spaces=10, catchment_population=30_000),
        "sessions_held": 8, "attendees": 160, "donations": 80,
        "usable_units": 64, "total_cost_minor": 400_000}
    return make_evaluation(evaluation_id, **{**base, **changes})


def test_keep_relocate_drop_reasons_exactly() -> None:
    keep = assess_site(make_evaluation())
    assert keep.recommendation is Recommendation.KEEP
    assert keep.reason_codes == () and keep.drop_recommended is False
    assert keep.trial_verdict is None
    relocate = assess_site(_relocate())
    assert relocate.scores.overall == Fraction(137, 200)
    assert relocate.recommendation is Recommendation.RELOCATE
    assert relocate.drop_reasons == ()
    assert relocate.relocate_reasons == (
        "weakest_dimension_low", "yield_below_target", "cost_above_ceiling")
    drop = assess_site(_drop())
    assert drop.scores.overall == Fraction(91, 300)
    assert drop.recommendation is Recommendation.DROP
    assert drop.drop_recommended is True
    assert drop.drop_reasons == (
        "power_inadequate", "space_inadequate", "overall_score_low",
        "yield_below_half_target", "cost_above_double_ceiling")
    assert drop.relocate_reasons == (
        "overall_below_minimum", "weakest_dimension_low",
        "yield_below_target", "cost_above_ceiling")
    assert drop.reason_codes == drop.drop_reasons + drop.relocate_reasons


def test_no_donations_is_its_own_drop_reason() -> None:
    result = assess_site(make_evaluation(
        attendees=100, donations=0, usable_units=0))
    assert result.drop_reasons == ("no_donations",)
    assert result.recommendation is Recommendation.DROP


def test_trial_verdict_respects_evidence_and_safety() -> None:
    trial = {"kind": SiteKind.TRIAL}
    assert assess_site(make_evaluation(
        **trial, sessions_held=2, attendees=120, donations=100,
        usable_units=90, total_cost_minor=150_000)).trial_verdict == "extend_trial"
    assert assess_site(make_evaluation(
        **trial, sessions_held=4, attendees=240, donations=200,
        usable_units=180, total_cost_minor=300_000)).trial_verdict == "adopt"
    assert assess_site(_relocate(**trial, sessions_held=4)).trial_verdict == \
        "extend_trial"
    assert assess_site(_relocate(**trial)).trial_verdict == "reject"  # 10 sessions
    assert assess_site(_drop(**trial)).trial_verdict == "reject"
    unsafe = make_evaluation(**trial, sessions_held=1, attendees=60,
                             donations=50, usable_units=45,
                             total_cost_minor=75_000,
                             measures=make_measures(available_power_kw=10))
    assert assess_site(unsafe).trial_verdict == "reject"  # safety beats evidence


def test_ranking_orders_by_verdict_score_yield_cost_then_id() -> None:
    keep = assess_site(make_evaluation())
    twin = assess_site(make_evaluation("SE-2", site_id="SITE-B"))
    relocate = assess_site(_relocate("SE-3", site_id="SITE-C"))
    drop = assess_site(_drop("SE-4", site_id="SITE-D"))
    ranked = rank_sites((drop, relocate, twin, keep))
    assert [(item.rank, item.assessment.evaluation.site_id) for item in ranked] == [
        (1, "SITE-A"), (2, "SITE-B"), (3, "SITE-C"), (4, "SITE-D")]
    assert ranked[0].score_gap_to_leader == 0
    assert ranked[2].score_gap_to_leader == Fraction(67, 80) - Fraction(137, 200)
    assert rank_sites(()) == ()
    refused("duplicate_site_ranking", lambda: rank_sites((keep, keep)))
