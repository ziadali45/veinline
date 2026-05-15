"""Ranking and summary over each site's latest evaluation."""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

from site_eval_helpers import (
    AT,
    make_drop_evaluation,
    make_evaluation,
    make_relocate_evaluation,
)
from veinline.site_eval import SiteKind
from veinline.site_eval_store import SiteEvalStore
from veinline.store import Store


def _seeded(store: Store) -> SiteEvalStore:
    sites = SiteEvalStore(store)
    # SITE-A was drop-grade last year; its newer keep evaluation is
    # the standing that ranking and summary must judge.
    sites.evaluate(make_drop_evaluation("SE-0"), at=AT - timedelta(days=365),
                   actor="ops-1")
    sites.evaluate(make_evaluation(), at=AT, actor="ops-1")
    sites.evaluate(make_relocate_evaluation("SE-2", site_id="SITE-B",
                                            site_name="Depot Annex"),
                   at=AT, actor="ops-1")
    sites.evaluate(make_drop_evaluation("SE-3", site_id="SITE-C",
                                        site_name="Old Scout Hut",
                                        kind=SiteKind.TRIAL),
                   at=AT, actor="ops-1")
    return sites


def test_ranking_uses_latest_per_site(store: Store) -> None:
    sites = _seeded(store)
    ranked = sites.ranking()
    assert [item.rank for item in ranked] == [1, 2, 3]
    assert [item.assessment.evaluation.site_id for item in ranked] == [
        "SITE-A", "SITE-B", "SITE-C"]
    assert ranked[0].assessment.evaluation.evaluation_id == "SE-1"
    page = sites.ranking(limit=1, offset=2)
    assert page[0].rank == 3  # global rank, not restarted per page
    trials = sites.ranking(kind=SiteKind.TRIAL)
    assert [item.assessment.evaluation.site_id for item in trials] == ["SITE-C"]


def test_summary_aggregates_exactly(store: Store) -> None:
    summary = _seeded(store).summary()
    assert (summary.keep_sites, summary.relocate_sites) == (1, 1)
    assert summary.drop_sites == ("SITE-C",)
    assert summary.drop_recommended is True
    assert summary.trial_sites == 1
    assert summary.total_sessions == 30
    assert summary.total_attendees == 1_280
    assert summary.total_donations == 980
    assert summary.total_usable_units == 874
    assert summary.total_cost_minor == 1_900_000
    assert summary.cost_per_donation_minor == Fraction(95_000, 49)
    assert summary.cost_per_usable_minor == Fraction(950_000, 437)
    assert summary.mean_overall_score == Fraction(2_191, 3_600)
    assert summary.best_site == "SITE-A" and summary.worst_site == "SITE-C"


def test_empty_summary_has_no_fabricated_figures(store: Store) -> None:
    summary = SiteEvalStore(store).summary()
    assert summary.ranked == () and summary.drop_recommended is False
    assert summary.cost_per_donation_minor is None
    assert summary.mean_overall_score is None
    assert summary.best_site is None and summary.worst_site is None
