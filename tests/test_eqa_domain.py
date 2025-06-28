"""EQA domain: validation, exact z boundaries, cumulative standing."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

import pytest

from conftest import refused
from eqa_helpers import make_distribution, make_result, make_sample, make_scheme, scored_at_z
from veinline import eqa


def test_scheme_validation_normalises_and_bounds_frequency() -> None:
    scheme = eqa.validate_scheme(replace(make_scheme(), name="  Grouping  ", notes=" x "))
    assert (scheme.name, scheme.notes) == ("Grouping", "x")
    refused("distributions_per_year_out_of_range",
            lambda: eqa.validate_scheme(replace(make_scheme(), distributions_per_year=0)))
    refused("distributions_per_year_out_of_range",
            lambda: eqa.validate_scheme(replace(make_scheme(), distributions_per_year=53)))
    refused("blank_provider", lambda: eqa.validate_scheme(replace(make_scheme(), provider=" ")))
    assert eqa.EqaDiscipline.parse("blood-grouping") is eqa.EqaDiscipline.BLOOD_GROUPING
    refused("unknown_discipline", lambda: eqa.EqaDiscipline.parse("astrology"))


def test_distribution_lifecycle_and_overdue() -> None:
    planned = eqa.validate_distribution(make_distribution())
    opened = planned.transition_to(eqa.DistributionStatus.OPEN)
    submitted = opened.transition_to(eqa.DistributionStatus.SUBMITTED)
    evaluated = submitted.transition_to(eqa.DistributionStatus.EVALUATED)
    closed = evaluated.transition_to(eqa.DistributionStatus.CLOSED)
    assert closed.status is eqa.DistributionStatus.CLOSED
    assert planned.transition_to(eqa.DistributionStatus.CANCELLED).status \
        is eqa.DistributionStatus.CANCELLED
    for current, target in ((planned, eqa.DistributionStatus.SUBMITTED),
                            (submitted, eqa.DistributionStatus.CANCELLED),
                            (evaluated, eqa.DistributionStatus.OPEN)):
        refused("invalid_distribution_transition",
                lambda current=current, target=target: current.transition_to(target))
    assert eqa.DistributionStatus.parse("evaluated") is eqa.DistributionStatus.EVALUATED
    refused("unknown_distribution_status", lambda: eqa.DistributionStatus.parse("lost"))
    assert planned.is_overdue(date(2026, 12, 21)) and not planned.is_overdue(date(2026, 12, 20))
    assert not submitted.is_overdue(date(2027, 1, 1))
    refused("closes_before_issued", lambda: eqa.validate_distribution(
        replace(planned, closes_on=date(2026, 11, 30))))


def test_sample_assigned_pair_rules() -> None:
    assert eqa.validate_sample(make_sample()).is_assigned
    unassigned = eqa.validate_sample(make_sample(assigned_value=None, assigned_sd=None))
    assert not unassigned.is_assigned
    refused("assigned_pair_incomplete",
            lambda: eqa.validate_sample(make_sample(assigned_sd=None)))
    refused("assigned_pair_incomplete",
            lambda: eqa.validate_sample(make_sample(assigned_value=None)))
    for sd in ("0", "-1"):
        refused("assigned_sd_not_positive",
                lambda sd=sd: eqa.validate_sample(make_sample(assigned_sd=Decimal(sd))))
    refused("invalid_assigned_value",
            lambda: eqa.validate_sample(make_sample(assigned_value=Decimal("NaN"))))
    refused("invalid_analyte", lambda: eqa.validate_sample(make_sample(analyte="anti hiv")))


def test_result_validation() -> None:
    assert eqa.validate_result(make_result(z="1.5")).value == Decimal("107.5")
    refused("invalid_value", lambda: eqa.validate_result(make_result(value=Decimal("Infinity"))))
    refused("blank_method", lambda: eqa.validate_result(replace(make_result(), method=" ")))
    with pytest.raises(Exception, match="timezone"):
        eqa.validate_result(replace(make_result(), reported_at=datetime(2026, 12, 24, 8, 0)))


@pytest.mark.parametrize(("value", "assigned", "sd", "expected"), [
    ("100", "100", "5", Fraction(0)),
    ("110", "100", "5", Fraction(2)),
    ("90", "100", "5", Fraction(-2)),
    ("115", "100", "5", Fraction(3)),
    ("85", "100", "5", Fraction(-3)),
    ("112.5", "100", "5", Fraction(5, 2)),
    ("1", "0.1", "0.3", Fraction(3)),  # exact where floats would drift
    ("0.3", "0.1", "0.1", Fraction(2)),
])
def test_exact_z_scores(value: str, assigned: str, sd: str, expected: Fraction) -> None:
    assert eqa.eqa_z_score(Decimal(value), Decimal(assigned), Decimal(sd)) == expected


def test_z_score_refuses_unusable_sd() -> None:
    refused("assigned_sd_not_positive",
            lambda: eqa.eqa_z_score(Decimal("1"), Decimal("1"), Decimal("0")))
    refused("invalid_value", lambda: eqa.eqa_z_score(Decimal("NaN"), Decimal("1"), Decimal("1")))


@pytest.mark.parametrize(("z", "band"), [
    (Fraction(0), eqa.PerformanceClass.SATISFACTORY),
    (Fraction(2), eqa.PerformanceClass.SATISFACTORY),
    (Fraction(-2), eqa.PerformanceClass.SATISFACTORY),
    (Fraction(20001, 10000), eqa.PerformanceClass.QUESTIONABLE),
    (Fraction(3), eqa.PerformanceClass.QUESTIONABLE),
    (Fraction(-3), eqa.PerformanceClass.QUESTIONABLE),
    (Fraction(30001, 10000), eqa.PerformanceClass.UNSATISFACTORY),
    (Fraction(-7, 2), eqa.PerformanceClass.UNSATISFACTORY),
])
def test_classification_boundaries(z: Fraction, band: eqa.PerformanceClass) -> None:
    assert eqa.classify_z(z) is band
    assert band.is_poor is (band is not eqa.PerformanceClass.SATISFACTORY)


def test_score_result_bias_and_unassigned() -> None:
    scored = eqa.score_result(make_result(z="2.5"), make_sample())
    assert scored is not None
    assert (scored.z, scored.classification) == (Fraction(5, 2), eqa.PerformanceClass.QUESTIONABLE)
    assert (scored.bias, scored.bias_percent) == (Fraction(25, 2), Fraction(25, 2))
    zero_assigned = make_sample(assigned_value=Decimal("0"), assigned_sd=Decimal("2"))
    scored_zero = eqa.score_result(make_result(value=Decimal("5")), zero_assigned)
    assert scored_zero is not None and scored_zero.bias_percent is None
    assert scored_zero.classification is eqa.PerformanceClass.QUESTIONABLE
    assert eqa.score_result(make_result(), make_sample(assigned_value=None,
                                                  assigned_sd=None)) is None
    refused("result_sample_mismatch",
            lambda: eqa.score_result(make_result(sample_id="SMP-9"), make_sample()))
    refused("result_sample_mismatch",
            lambda: eqa.score_result(make_result(distribution_id="DIST-9"), make_sample()))


def test_corrective_link_needs_a_target() -> None:
    link = eqa.CorrectiveActionLink("LINK-1", "RES-1", "z 3.4 investigated",
                                nonconformance_id="NC-1")
    assert eqa.validate_link(link).capa_id is None
    assert eqa.validate_link(replace(link, nonconformance_id=None, capa_id="CAPA-1")).capa_id
    refused("corrective_link_empty",
            lambda: eqa.validate_link(replace(link, nonconformance_id=None)))
    refused("blank_reason", lambda: eqa.validate_link(replace(link, reason=" ")))


def test_cumulative_summary_exact_aggregates() -> None:
    scored = [scored_at_z(1, "1"), scored_at_z(2, "-2"), scored_at_z(3, "2.5"),
              scored_at_z(4, "4")]
    summary = eqa.summarise_performance("LAB-1", "haemoglobin", scored)
    assert (summary.count, summary.counts.satisfactory, summary.counts.questionable,
            summary.counts.unsatisfactory, summary.poor) == (4, 2, 1, 1, 2)
    assert summary.satisfactory_rate == Fraction(1, 2)
    assert summary.mean_z == Fraction(11, 8) and summary.mean_abs_z == Fraction(19, 8)
    assert summary.max_abs_z == Fraction(4)
    assert summary.latest_classification is eqa.PerformanceClass.UNSATISFACTORY
    assert summary.worst_classification is eqa.PerformanceClass.UNSATISFACTORY
    empty = eqa.summarise_performance("LAB-1", None, [])
    assert empty.count == 0 and empty.satisfactory_rate is None and empty.mean_z is None
    assert empty.latest_classification is None and empty.worst_classification is None
    assert not empty.persistent_poor
    clean = eqa.summarise_performance("LAB-1", "haemoglobin", [scored_at_z(1, "0.5")])
    assert clean.worst_classification is eqa.PerformanceClass.SATISFACTORY
    assert clean.satisfactory_rate == Fraction(1)


def test_persistent_poor_rules() -> None:
    two_bad = [scored_at_z(1, "3.5"), scored_at_z(2, "-4")]
    assert eqa.persistent_reasons(two_bad) == (
        "two_consecutive_unsatisfactory", "unsatisfactory_two_of_last_three")
    same_side = [scored_at_z(i, z) for i, z in enumerate(["2.5", "2.6", "2.7"], start=1)]
    assert eqa.persistent_reasons(same_side) == (
        "three_consecutive_poor_same_side", "repeated_questionable_or_worse")
    scattered = [scored_at_z(i, z) for i, z in
                 enumerate(["2.5", "0", "-2.5", "0", "2.5"], start=1)]
    assert eqa.persistent_reasons(scattered) == ("repeated_questionable_or_worse",)
    recovered = [scored_at_z(i, z) for i, z in enumerate(["4", "4", "0"], start=1)]
    assert "two_consecutive_unsatisfactory" not in eqa.persistent_reasons(recovered)
    assert eqa.persistent_reasons([scored_at_z(1, "4")]) == ()
    assert eqa.persistent_reasons([]) == ()


def test_performance_by_analyte_groups_and_refuses_mixed() -> None:
    scored = [scored_at_z(1, "4"), scored_at_z(2, "0", analyte="platelets"),
              scored_at_z(3, "4")]
    by_analyte = eqa.performance_by_analyte(scored)
    assert list(by_analyte) == ["haemoglobin", "platelets"]
    assert by_analyte["haemoglobin"].persistent_poor
    assert not by_analyte["platelets"].persistent_poor
    overall = eqa.summarise_performance("LAB-1", None, scored)
    assert overall.persistent_reasons == () and overall.counts.unsatisfactory == 2
    other = replace(scored_at_z(4, "0"),
                    result=replace(scored_at_z(4, "0").result, participant_id="LAB-2"))
    refused("mixed_participants", lambda: eqa.performance_by_analyte([*scored, other]))
    assert eqa.performance_by_analyte([]) == {}


def test_performance_class_rank_orders_bands_worst_last() -> None:
    bands = (eqa.PerformanceClass.SATISFACTORY, eqa.PerformanceClass.QUESTIONABLE,
             eqa.PerformanceClass.UNSATISFACTORY)
    assert [band.rank for band in bands] == [0, 1, 2]
    assert max(bands, key=lambda band: band.rank) is eqa.PerformanceClass.UNSATISFACTORY
    assert [band.is_poor for band in bands] == [False, True, True]
