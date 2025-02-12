"""Domain: QC lots, exact z-scores, Westgard rules, chart statistics."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

import pytest

from conftest import refused
from lab_qc_helpers import RUN_AT, make_qc_lot, value_at_z
from veinline.lab_qc import (
    QcLevel,
    QcRun,
    QcVerdict,
    decimal_text,
    evaluate_z_series,
    parse_qc_decimal,
    summarise_values,
    validate_qc_lot,
    validate_qc_run,
    z_score,
)


def zs(*values: str) -> list[Fraction]:
    return [Fraction(value) for value in values]


def verdict_rules(series: list[Fraction]) -> tuple[QcVerdict, tuple[str, ...]]:
    outcome = evaluate_z_series(series)
    return outcome.verdict, outcome.rules


def test_level_parses_and_lot_normalises() -> None:
    assert QcLevel.parse("high") is QcLevel.HIGH
    refused("unknown_qc_level", lambda: QcLevel.parse("medium"))
    checked = validate_qc_lot(make_qc_lot(lot_number="  QC-9  ", notes="  opened "))
    assert (checked.lot_number, checked.notes) == ("QC-9", "opened")
    assert not checked.is_expired_on(date(2027, 6, 30))
    assert checked.is_expired_on(date(2027, 7, 1))


@pytest.mark.parametrize("sd", [Decimal("0"), Decimal("-1.5")])
def test_target_sd_must_be_positive(sd: Decimal) -> None:
    refused("target_sd_not_positive", lambda: validate_qc_lot(make_qc_lot(target_sd=sd)))


def test_lot_refuses_blank_unit_and_absurd_targets() -> None:
    refused("blank_unit", lambda: validate_qc_lot(make_qc_lot(unit=" ")))
    refused("target_mean_out_of_range",
            lambda: validate_qc_lot(make_qc_lot(target_mean=Decimal("1000000001"))))
    refused("invalid_target_sd",
            lambda: validate_qc_lot(make_qc_lot(target_sd=Decimal("NaN"))))


@pytest.mark.parametrize("text", ["", "abc", "NaN", "Infinity", "1_000", "1.2.3"])
def test_decimal_parsing_refuses_non_readings(text: str) -> None:
    refused("invalid_value", lambda: parse_qc_decimal(text, "value"))


def test_decimal_parsing_is_exact_and_canonical() -> None:
    assert parse_qc_decimal(" 2.50 ", "value") == Decimal("2.50")
    assert parse_qc_decimal("1e2", "value") == Decimal("100")
    assert decimal_text(Decimal("2.500")) == "2.5"
    assert decimal_text(Decimal("0.00")) == "0"
    assert decimal_text(Decimal("1E+3")) == "1000"
    refused("value_out_of_range", lambda: parse_qc_decimal("1000000001", "value"))


def test_z_score_is_the_exact_fraction() -> None:
    lot = make_qc_lot(target_mean=Decimal("2.5"), target_sd=Decimal("0.3"))
    # (3.1 - 2.5) / 0.3 is exactly 2, where binary floats give
    # 1.9999999999999998 and would miss a boundary rule.
    assert z_score(lot, Decimal("3.1")) == Fraction(2)
    assert z_score(lot, Decimal("1.9")) == Fraction(-2)
    assert z_score(make_qc_lot(), value_at_z("2.5")) == Fraction(5, 2)
    refused("invalid_value", lambda: z_score(lot, Decimal("Infinity")))


def test_run_validation_needs_aware_moment_and_actor() -> None:
    run = QcRun("QCR-1", "QC-1", Decimal("101"), RUN_AT, "tech-1")
    assert validate_qc_run(run).value == Decimal("101")
    naive = replace(run, performed_at=datetime(2026, 12, 24, 8, 0))
    refused("naive_datetime", lambda: validate_qc_run(naive))
    refused("blank_performed_by", lambda: validate_qc_run(replace(run, performed_by=" ")))


@pytest.mark.parametrize(("series", "verdict", "rules"), [
    (zs("0"), QcVerdict.ACCEPT, ()),
    (zs("2"), QcVerdict.ACCEPT, ()),  # exactly 2s exceeds nothing
    (zs("-2"), QcVerdict.ACCEPT, ()),
    (zs("2.5"), QcVerdict.WARNING, ("1-2s",)),
    (zs("-2.5"), QcVerdict.WARNING, ("1-2s",)),
    (zs("3"), QcVerdict.WARNING, ("1-2s",)),  # exactly 3s is not 1-3s
    (zs("3.5"), QcVerdict.REJECT, ("1-2s", "1-3s")),
    (zs("-3.5"), QcVerdict.REJECT, ("1-2s", "1-3s")),
])
def test_single_run_rules(series: list[Fraction], verdict: QcVerdict,
                          rules: tuple[str, ...]) -> None:
    outcome = evaluate_z_series(series)
    assert (outcome.verdict, outcome.rules, outcome.z) == (verdict, rules, series[-1])


@pytest.mark.parametrize(("series", "rules"), [
    (zs("2.5", "2.1"), ("1-2s", "2-2s")),
    (zs("-2.5", "-2.1"), ("1-2s", "2-2s")),
    (zs("2.5", "-2.5"), ("1-2s", "R-4s")),
    (zs("-2.5", "2.5"), ("1-2s", "R-4s")),
    (zs("1.5", "1.2", "1.8", "1.1"), ("4-1s",)),
    (zs("-1.5", "-1.2", "-1.8", "-1.1"), ("4-1s",)),
    (zs(*["0.5"] * 10), ("10x",)),
    (zs(*["-0.5"] * 10), ("10x",)),
])
def test_sequence_rejection_rules(series: list[Fraction], rules: tuple[str, ...]) -> None:
    assert verdict_rules(series) == (QcVerdict.REJECT, rules)


@pytest.mark.parametrize("series", [
    zs("2.5", "1.5"),  # second run back inside 2s: no 2-2s
    zs("2.5", "-1.5"),  # straddle but range within 4s: no R-4s
    zs("1.5", "1.2", "-1.8", "1.1"),  # sign change breaks 4-1s
    zs("1.5", "1.2", "1.8"),  # only three beyond 1s
    zs(*["0.5"] * 9),  # nine same-side runs is not 10x yet
    zs(*["0.5"] * 9, "0"),  # a zero z breaks the 10x run
    zs(*["0.5"] * 5, *["-0.5"] * 5),
])
def test_near_miss_sequences_accept(series: list[Fraction]) -> None:
    assert verdict_rules(series) == (QcVerdict.ACCEPT, ())


def test_rules_look_only_at_the_latest_window() -> None:
    # An old rejection leaves the window once later runs behave:
    # the series recovers instead of rejecting forever.
    recovered = evaluate_z_series(zs("3.5", "0.2", "-0.1"))
    assert recovered.verdict is QcVerdict.ACCEPT
    refused("qc_series_empty", lambda: evaluate_z_series([]))


def test_summary_statistics_are_exact() -> None:
    lot = make_qc_lot()
    values = [Decimal("95"), Decimal("100"), Decimal("105"), Decimal("110")]
    summary = summarise_values(lot, values)
    assert summary.count == 4
    assert summary.mean == Fraction(205, 2)
    # Sample variance of deviations -7.5, -2.5, 2.5, 7.5 over n-1.
    assert summary.variance == Fraction(125, 3)
    assert summary.bias == Fraction(5, 2)
    assert summary.bias_percent == Fraction(5, 2)
    assert summary.sd is not None and summary.cv_percent is not None
    assert abs(summary.sd * summary.sd - Decimal(125) / Decimal(3)) < Decimal("1e-24")
    expected_cv = summary.sd / Decimal("102.5") * 100
    assert abs(summary.cv_percent - expected_cv) < Decimal("1e-24")


def test_summary_degenerate_cases_report_none_not_zero() -> None:
    lot = make_qc_lot()
    empty = summarise_values(lot, [])
    assert (empty.count, empty.mean, empty.sd, empty.bias) == (0, None, None, None)
    single = summarise_values(lot, [Decimal("110")])
    assert single.mean == Fraction(110) and single.bias == Fraction(10)
    assert (single.variance, single.sd, single.cv_percent) == (None, None, None)
    zero_target = summarise_values(make_qc_lot(target_mean=Decimal("0")),
                                   [Decimal("-5"), Decimal("5")])
    assert zero_target.mean == Fraction(0)
    assert zero_target.cv_percent is None and zero_target.bias_percent is None
    assert zero_target.variance == Fraction(50)
