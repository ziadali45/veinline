"""Site-evaluation store: record, latest, list, audit, refusals."""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

from conftest import refused
from site_eval_helpers import AT, make_evaluation, make_measures
from veinline.site_eval import Recommendation, SiteKind
from veinline.site_eval_store import SiteEvalStore
from veinline.store import Store


def test_evaluate_round_trip_latest_and_audit(store: Store) -> None:
    sites = SiteEvalStore(store)
    first = sites.evaluate(make_evaluation(), at=AT, actor="ops-1")
    assert first.recommendation is Recommendation.KEEP
    assert first.cost_per_donation_minor == 1_500
    later = sites.evaluate(
        make_evaluation("SE-2", sessions_held=10, attendees=400, donations=300,
                        usable_units=270, total_cost_minor=600_000,
                        measures=make_measures(access_minutes=60, space_sqm=160,
                                               available_power_kw=50,
                                               parking_spaces=20,
                                               catchment_population=60_000)),
        at=AT + timedelta(days=30), actor="ops-2")
    assert later.recommendation is Recommendation.RELOCATE
    latest = sites.latest_for_site("SITE-A")
    assert latest.evaluation.evaluation_id == "SE-2"
    assert latest.evaluation.actor == "ops-2"
    assert sites.get_evaluation("SE-1").evaluation == make_evaluation()
    assert [item.evaluation.evaluation_id
            for item in sites.list_evaluations()] == ["SE-1", "SE-2"]
    assert store.schema_version >= 63
    actions = [row["action"] for row in store.query(
        "SELECT action FROM audit_log ORDER BY audit_id")]
    assert actions == ["site_eval.evaluate", "site_eval.evaluate"]
    actors = [row["actor"] for row in store.query(
        "SELECT actor FROM audit_log ORDER BY audit_id")]
    assert actors == ["ops-1", "ops-2"]
    detail = store.query(
        "SELECT detail FROM audit_log ORDER BY audit_id")[0]["detail"]
    assert "score 67/80" in detail and "recommendation keep" in detail


def test_list_filters_by_kind_and_pages(store: Store) -> None:
    sites = SiteEvalStore(store)
    sites.evaluate(make_evaluation(), at=AT, actor="ops-1")
    sites.evaluate(make_evaluation("SE-2", site_id="SITE-B", kind=SiteKind.TRIAL),
                   at=AT, actor="ops-1")
    trials = sites.list_evaluations(kind=SiteKind.TRIAL)
    assert [item.evaluation.site_id for item in trials] == ["SITE-B"]
    assert trials[0].trial_verdict == "adopt"  # 12 keep-grade sessions
    page = sites.list_evaluations(limit=1, offset=1)
    assert [item.evaluation.evaluation_id for item in page] == ["SE-2"]
    refused("bad_page", lambda: sites.list_evaluations(limit=0))


def test_store_refusals_leave_nothing_partial(store: Store) -> None:
    sites = SiteEvalStore(store)
    sites.evaluate(make_evaluation(), at=AT, actor="ops-1")
    refused("duplicate_evaluation", lambda: sites.evaluate(
        make_evaluation(), at=AT, actor="ops-1"))
    refused("evaluation_not_found", lambda: sites.get_evaluation("SE-9"))
    refused("site_not_found", lambda: sites.latest_for_site("SITE-Z"))
    refused("donations_exceed_attendees", lambda: sites.evaluate(
        make_evaluation("SE-3", donations=721), at=AT, actor="ops-1"))
    refused("blank_actor", lambda: sites.evaluate(
        make_evaluation("SE-3"), at=AT, actor="  "))
    assert len(sites.list_evaluations()) == 1
    assert sites.latest_for_site("SITE-A").scores.overall == Fraction(67, 80)
