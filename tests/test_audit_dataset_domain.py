"""National audit dataset domain: definitions, completeness, validation."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import refused
from veinline import audit_dataset as ad

SUBMITTED = datetime(2026, 4, 15, 9, 0, tzinfo=timezone.utc)


def submission(**overrides: object) -> ad.AuditDatasetSubmission:
    base = ad.AuditDatasetSubmission(
        "SUB-1", "SITE-A", date(2026, 1, 1), date(2026, 3, 31),
        ad.AuditIndicator.APPROPRIATE_RED_CELL, 110, 10, 100, 80, SUBMITTED, "auditor-1")
    return replace(base, **overrides)  # type: ignore[arg-type]


def fields(eligible: int = 110, **present: int) -> tuple[ad.FieldCompleteness, ...]:
    return tuple(ad.FieldCompleteness("SUB-1", item.field_name,
                                      present.get(item.field_name, eligible), eligible)
                 for item in ad.REQUIRED_FIELDS)


def test_case_definitions_cover_every_indicator_with_direction() -> None:
    assert set(ad.CASE_DEFINITIONS) == set(ad.AuditIndicator)
    wastage = ad.CASE_DEFINITIONS[ad.AuditIndicator.COMPONENT_WASTAGE]
    assert wastage.higher_is_better is False and wastage.minimum_denominator == 50
    assert submission().definition.title == "Appropriate red-cell transfusion"
    assert submission().rate == Fraction(4, 5)
    assert submission(denominator=0, numerator=0, excluded_cases=110).rate is None


def test_completeness_score_is_weighted_and_exact() -> None:
    # Weights total 17; losing 11 case_ref (w3) and 22 transfused_at (w1)
    # of 110 eligible: (17*110 - 33 - 22) / (17*110) = 1815/1870 = 33/34.
    scored = fields(case_ref=99, transfused_at=88)
    assert ad.completeness_score(scored) == Fraction(33, 34)
    assert ad.completeness_score(fields(0)) is None
    assert scored[0].fraction == Fraction(9, 10)
    assert ad.FieldCompleteness("SUB-1", "case_ref", 0, 0).fraction is None


def test_validate_normalises_and_orders_fields() -> None:
    checked, ordered = ad.validate_submission(
        submission(submission_id=" SUB-1 ", site_code=" SITE-A "),
        tuple(reversed(fields())))
    assert (checked.submission_id, checked.site_code) == ("SUB-1", "SITE-A")
    assert [item.field_name for item in ordered] == list(ad.FIELD_WEIGHTS)


def test_validate_refuses_impossible_cross_field_counts() -> None:
    refused("audit_dataset_numerator_above_denominator",
            lambda: ad.validate_submission(submission(numerator=101), fields()))
    refused("audit_dataset_cases_unreconciled",
            lambda: ad.validate_submission(submission(excluded_cases=9), fields()))
    refused("audit_dataset_period_inverted", lambda: ad.validate_submission(
        submission(period_end=date(2025, 12, 31)), fields()))
    refused("audit_dataset_period_too_long", lambda: ad.validate_submission(
        submission(period_start=date(2025, 1, 1)), fields()))
    refused("audit_dataset_submitted_early", lambda: ad.validate_submission(
        submission(submitted_at=datetime(2026, 3, 1, tzinfo=timezone.utc)), fields()))
    refused("audit_dataset_fields_incomplete",
            lambda: ad.validate_submission(submission(), fields()[:-1]))
    refused("audit_dataset_expected_mismatch", lambda: ad.validate_submission(
        submission(), fields(100)))
    refused("audit_dataset_present_above_expected", lambda: ad.validate_submission(
        submission(), fields(case_ref=111)))


def test_validation_report_flags_incomplete_without_refusing() -> None:
    clean = ad.validation_report(submission(), fields())
    assert clean.complete and clean.completeness == 1 and clean.missing_fields == ()
    thin = submission(eligible_cases=40, excluded_cases=20, denominator=20, numerator=10,
                      submitted_at=datetime(2026, 8, 1, tzinfo=timezone.utc))
    report = ad.validation_report(thin, fields(40, indication=20))
    assert report.completeness == Fraction(31, 34)  # (17*40-3*20)/(17*40)
    assert report.missing_fields == ("indication",)
    assert report.issues == ("completeness_below_threshold", "denominator_below_minimum",
                             "excluded_share_high", "submitted_late")
    empty = ad.validation_report(
        submission(eligible_cases=0, excluded_cases=0, denominator=0, numerator=0), fields(0))
    assert empty.issues == ("no_eligible_cases", "denominator_zero") and not empty.complete


def peer(site: str, numerator: int, denominator: int = 100) -> ad.PeerRate:
    return ad.PeerRate(site, numerator, denominator, Fraction(1))


def test_funnel_limits_are_exact_normal_approximation() -> None:
    # p=4/5, n=100: se = sqrt(.8*.2/100) = .04 exactly, so the 95%
    # band is .8 +/- 1.96*.04 = [.7216, .8784] and 99.8% is
    # .8 +/- 3.09*.04 = [.6764, .9236], as exact fractions.
    limits = ad.funnel_limits(Fraction(4, 5), 100)
    assert (limits.lower_95, limits.upper_95) == (Fraction(451, 625), Fraction(549, 625))
    assert (limits.lower_998, limits.upper_998) == (Fraction(1691, 2500), Fraction(2309, 2500))
    edge = ad.funnel_limits(Fraction(0), 50)
    assert (edge.lower_95, edge.upper_998) == (0, 0)  # clamped, never negative
    refused("audit_dataset_pooled_out_of_range", lambda: ad.funnel_limits(Fraction(3, 2), 10))
    refused("denominator_out_of_range", lambda: ad.funnel_limits(Fraction(1, 2), 0))


def test_outlier_classification_is_direction_aware() -> None:
    limits = ad.funnel_limits(Fraction(4, 5), 100)
    assert ad.classify_outlier(Fraction(4, 5), limits, higher_is_better=True) == (
        ad.OutlierFlag.WITHIN, False)
    assert ad.classify_outlier(limits.lower_95, limits, higher_is_better=True) == (
        ad.OutlierFlag.WITHIN, False)  # on the limit is inside it
    assert ad.classify_outlier(Fraction(7, 10), limits, higher_is_better=True) == (
        ad.OutlierFlag.ALERT, True)
    assert ad.classify_outlier(Fraction(3, 5), limits, higher_is_better=True) == (
        ad.OutlierFlag.OUTLIER, True)
    # Implausibly good flags too, but is not adverse; for wastage
    # (lower is better) the same high rate is the adverse tail.
    assert ad.classify_outlier(Fraction(19, 20), limits, higher_is_better=True) == (
        ad.OutlierFlag.OUTLIER, False)
    assert ad.classify_outlier(Fraction(19, 20), limits, higher_is_better=False) == (
        ad.OutlierFlag.OUTLIER, True)


def test_benchmark_percentiles_quartiles_and_rank_are_exact() -> None:
    peers = (peer("SITE-A", 80), peer("SITE-B", 60), peer("SITE-C", 90), peer("SITE-D", 80))
    result = ad.benchmark(submission(), fields(), peers, excluded_peers=2)
    assert result.rate == Fraction(4, 5) and result.pooled_rate == Fraction(31, 40)
    # Sorted rates 3/5, 4/5, 4/5, 9/10: nearest-rank quartiles.
    assert (result.first_quartile, result.median_rate, result.third_quartile) == (
        Fraction(3, 5), Fraction(4, 5), Fraction(4, 5))
    # One site below, two tied (incl. self): (2*1+2)/(2*4) = 1/2.
    assert result.percentile == Fraction(1, 2) and result.rank == 2
    assert result.peers == 4 and result.excluded_peers == 2
    assert result.flag is ad.OutlierFlag.WITHIN and not result.needs_attention


def test_benchmark_lower_is_better_and_refusals() -> None:
    wastage = submission(indicator=ad.AuditIndicator.COMPONENT_WASTAGE,
                         eligible_cases=100, excluded_cases=0, numerator=20)
    peers = (peer("SITE-A", 20), peer("SITE-B", 5), peer("SITE-C", 10))
    result = ad.benchmark(wastage, fields(100), peers)
    assert result.rank == 3 and result.percentile == Fraction(5, 6)
    refused("audit_dataset_site_not_in_peers",
            lambda: ad.benchmark(submission(), fields(), peers[1:]))
    refused("audit_dataset_denominator_zero", lambda: ad.benchmark(
        submission(denominator=0, numerator=0, excluded_cases=110), fields(), peers))
    assert ad.peer_eligible(submission(), fields())
    assert not ad.peer_eligible(submission(), fields(indication=0))
    assert not ad.peer_eligible(submission(denominator=20, numerator=10,
                                            excluded_cases=90), fields())
