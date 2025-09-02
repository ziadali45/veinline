"""Retention store reads: histories, at-risk ranking, cohort summary."""

from datetime import date
from fractions import Fraction

from conftest import refused
from retention_helpers import AS_OF, add_donor, defer, give, seed_retention_base
from veinline import retention as rt
from veinline.assessment_store import AssessmentStore
from veinline.retention_store import RetentionStore
from veinline.store import Store


def test_histories_assemble_real_record(store: Store) -> None:
    seed_retention_base(store)
    histories = {item.donor_id: item
                 for item in RetentionStore(store).histories(as_of=AS_OF)}
    assert list(histories) == ["D-1", "D-2", "D-3", "D-4", "D-5"]
    lapsed = histories["D-1"]
    assert lapsed.donation_dates == (date(2024, 6, 1), date(2025, 6, 1))
    assert lapsed.component_count == 3 and lapsed.deferral_count == 1
    assert lapsed.returned_after_deferral is True
    assert lapsed.deferral_episodes[0].ended_on == date(2024, 10, 1)
    assert lapsed.deferral_episodes[0].returned_on == date(2025, 6, 1)
    assert histories["D-4"].opted_out is True
    assert histories["D-5"].donation_count == 0
    assert histories["D-2"].distance_band is rt.DistanceBand.UNKNOWN


def test_histories_respect_as_of(store: Store) -> None:
    seed_retention_base(store)
    early = {item.donor_id: item for item in
             RetentionStore(store).histories(as_of=date(2024, 12, 31))}
    assert early["D-1"].donation_count == 1
    assert early["D-1"].component_count == 2
    assert early["D-1"].returned_after_deferral is False
    assert early["D-2"].donation_count == 0


def test_lifted_deferral_ends_at_lift(store: Store) -> None:
    add_donor(store, "D-1")
    give(store, "D-1", "DON-1", date(2025, 1, 1))
    defer(store, "D-1", "DEF-1", recorded=date(2025, 2, 1),
          until=date(2025, 8, 1))
    AssessmentStore(store).lift_deferral("DEF-1", on=date(2025, 5, 1),
                                         actor="nurse-1")
    give(store, "D-1", "DON-2", date(2025, 6, 1))
    history = RetentionStore(store).histories(as_of=AS_OF)[0]
    assert history.deferral_episodes[0].ended_on == date(2025, 5, 1)
    assert history.deferral_episodes[0].returned_on == date(2025, 6, 1)


def test_at_risk_ranking_total_and_paging(store: Store) -> None:
    seed_retention_base(store)
    report = RetentionStore(store).at_risk(as_of=AS_OF)
    assert report.total == 3
    assert [item.donor_id for item in report.assessments] == ["D-4", "D-5", "D-1"]
    assert [item.risk_score for item in report.assessments] == [57, 57, 54]
    assert report.assessments[2].factors == rt.RiskFactors(30, 14, 3, 7)
    page = RetentionStore(store).at_risk(as_of=AS_OF, limit=1, offset=1)
    assert [item.donor_id for item in page.assessments] == ["D-5"]
    assert page.total == 3
    strict = RetentionStore(store).at_risk(as_of=AS_OF, min_score=58)
    assert strict.total == 0 and strict.assessments == ()
    refused("min_score_out_of_range",
            lambda: RetentionStore(store).at_risk(as_of=AS_OF, min_score=-1))
    refused("bad_page",
            lambda: RetentionStore(store).at_risk(as_of=AS_OF, limit=0))


def test_at_risk_excludes_retired(store: Store) -> None:
    add_donor(store, "D-1")
    give(store, "D-1", "DON-OLD", date(2020, 1, 1))
    report = RetentionStore(store).at_risk(as_of=AS_OF, min_score=0)
    assert report.total == 0


def test_cohort_summary_totals(store: Store) -> None:
    seed_retention_base(store)
    summary = RetentionStore(store).cohort_summary(as_of=AS_OF)
    assert [curve.cohort for curve in summary.curves] == [
        "2024-Q2", "2025-Q1", "2026-Q4"]
    assert dict(summary.state_counts) == {
        rt.LifecycleState.NEW: 2, rt.LifecycleState.REGULAR: 1,
        rt.LifecycleState.LAPSED: 2, rt.LifecycleState.RETIRED: 0}
    assert (summary.donors, summary.total_donations,
            summary.total_components) == (5, 6, 9)
    assert summary.returns.rate == Fraction(1)
    assert summary.returns.median_days_to_return == Fraction(243)
    yearly = RetentionStore(store).cohort_summary(
        as_of=AS_OF, grain=rt.CohortGrain.YEAR)
    assert [curve.cohort for curve in yearly.curves] == ["2024", "2025", "2026"]
    assert yearly.curves[1].donors == 2
    assert yearly.curves[1].repeat_rate == Fraction(1, 2)
