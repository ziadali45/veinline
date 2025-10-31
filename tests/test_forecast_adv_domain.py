"""Advanced forecasting domain: exact Holt-Winters arithmetic."""

from datetime import date, timedelta
from fractions import Fraction

from conftest import refused
from veinline.forecast_adv import (
    CandidateKind,
    EventAdjustment,
    ModelCandidate,
    SmoothingParams,
    accuracy,
    backtest,
    confidence_z,
    default_candidates,
    fit_holt_winters,
    forecast_points,
    poor_accuracy,
    seasonal_indices,
    select_model,
)
from veinline.forecasting import DemandPoint

START = date(2026, 12, 1)


def series(units: list[int]) -> tuple[DemandPoint, ...]:
    return tuple(DemandPoint(START + timedelta(days=i), u) for i, u in enumerate(units))


def test_seasonal_indices_exact_and_zero_sum() -> None:
    indices = seasonal_indices(series([10, 20, 12, 22, 14, 24]), 2)
    assert indices == (Fraction(-5), Fraction(5))
    # Part-season tail: normalised so the shape still sums to zero.
    tailed = seasonal_indices(series([10, 20, 12, 22, 14]), 2)
    assert sum(tailed, Fraction(0)) == 0
    assert tailed == (Fraction(-9, 2), Fraction(9, 2))
    refused("insufficient_history", lambda: seasonal_indices(series([1]), 7))
    refused("period_out_of_range", lambda: seasonal_indices(series([1, 2]), 1))


def test_holt_winters_exact_state_and_residuals() -> None:
    params = SmoothingParams(Fraction(1, 2), Fraction(1, 2), Fraction(1, 2), period=2)
    fit = fit_holt_winters(series([10, 20, 12, 22, 14, 24]), params)
    assert fit.level == Fraction(2491, 128) and fit.trend == Fraction(265, 256)
    assert fit.seasonal == (Fraction(-143, 32), Fraction(581, 128))
    assert fit.residuals == (Fraction(1), Fraction(-3, 4), Fraction(1, 16),
                             Fraction(-11, 64))
    assert fit.residual_mean == Fraction(9, 256)
    assert fit.residual_variance == Fraction(26067, 65536)
    assert fit.history_days == 6 and fit.last_day == date(2026, 12, 6)


def test_forecast_points_exact_interval_and_events() -> None:
    params = SmoothingParams(Fraction(1, 2), Fraction(1, 2), Fraction(1, 2), period=2)
    fit = fit_holt_winters(series([10, 20, 12, 22, 14, 24]), params)
    points = forecast_points(fit, 2)
    assert [p.day for p in points] == [date(2026, 12, 7), date(2026, 12, 8)]
    assert points[0].base == points[0].point == Fraction(4103, 256)
    assert points[0].half_width == 2  # ceil(1.96 * sqrt(26067/65536))
    assert (points[0].lower, points[0].upper) == (Fraction(3591, 256), Fraction(4615, 256))
    assert points[1].point == Fraction(3337, 128) and points[1].half_width == 2
    holiday = EventAdjustment(date(2026, 12, 7), "holiday", Fraction(1, 2), Fraction(1))
    adjusted = forecast_points(fit, 2, events=[holiday])[0]
    assert adjusted.point == Fraction(4103, 512) + 1
    assert adjusted.half_width == 1 and adjusted.event_name == "holiday"
    closure = EventAdjustment(date(2026, 12, 7), "closure", Fraction(0), Fraction(-3))
    floored = forecast_points(fit, 1, events=[closure])[0]
    assert floored.point == floored.lower == floored.upper == 0
    assert floored.base == Fraction(4103, 256)  # base stays visible


def test_flat_series_and_validation_refusals() -> None:
    fit = fit_holt_winters(series([4] * 14))
    assert (fit.level, fit.trend, fit.residual_variance) == (4, 0, 0)
    assert set(fit.seasonal) == {Fraction(0)}
    assert forecast_points(fit, 3)[2].point == 4
    refused("insufficient_history", lambda: fit_holt_winters(series([1] * 13)))
    refused("bad_alpha", lambda: SmoothingParams(alpha=Fraction(0)))
    refused("bad_beta", lambda: SmoothingParams(beta=Fraction(3, 2)))
    refused("bad_gamma", lambda: SmoothingParams(gamma=Fraction(-1, 10)))
    refused("bad_event_factor", lambda: EventAdjustment(START, "x", Fraction(-1)))
    refused("blank_event_name", lambda: EventAdjustment(START, "  "))
    assert confidence_z(Fraction(95, 100)) == Fraction(49, 25)
    refused("unknown_confidence", lambda: forecast_points(fit, 1, confidence=Fraction(96, 100)))
    stray = EventAdjustment(date(2027, 1, 1), "far", Fraction(2))
    refused("event_outside_horizon", lambda: forecast_points(fit, 2, events=[stray]))
    dup = [EventAdjustment(fit.last_day + timedelta(days=1), "a"),
           EventAdjustment(fit.last_day + timedelta(days=1), "b")]
    refused("duplicate_event_day", lambda: forecast_points(fit, 2, events=dup))


def test_accuracy_exact_mape_smape_bias() -> None:
    score = accuracy([10, 0, 20], [Fraction(12), Fraction(0), Fraction(10)])
    assert (score.mae, score.mse, score.bias) == (4, Fraction(104, 3), Fraction(-8, 3))
    assert score.mape == Fraction(7, 20) and score.mape_days == 2
    assert score.smape == Fraction(28, 99)
    assert (score.total_actual, score.total_predicted) == (30, 22)
    zero = accuracy([0, 0], [Fraction(0), Fraction(0)])
    assert zero.mape is None and zero.smape == 0 and not poor_accuracy(zero)
    assert poor_accuracy(score, Fraction(1, 4)) and not poor_accuracy(score)
    refused("bad_accuracy_series", lambda: accuracy([1], []))
    refused("bad_prediction", lambda: accuracy([1], [Fraction(-1)]))
    refused("bad_smape_threshold", lambda: poor_accuracy(score, Fraction(3)))


def test_backtest_expanding_window_exact() -> None:
    naive = ModelCandidate("naive", CandidateKind.SEASONAL_NAIVE,
                           SmoothingParams(period=2))
    result = backtest(series([10, 20, 12, 22, 14, 24]), naive, holdout_days=2)
    assert result.predictions == (Fraction(12), Fraction(22))
    assert result.actuals == (14, 24) and result.score.bias == -2
    assert result.score.smape == Fraction(36, 299)
    refused("insufficient_history", lambda: backtest(series([1] * 5), naive, 7))
    refused("holdout_days_out_of_range", lambda: backtest(series([1] * 30), naive, 0))


def test_model_selection_ranks_by_backtest() -> None:
    weekly = series([5, 5, 5, 5, 5, 20, 20] * 4)
    selection = select_model(weekly, holdout_days=7)
    # Perfect weekly shape: Holt-Winters and seasonal-naive both score
    # zero; the stated tie-break (name) puts holt-winters first.
    assert selection.chosen.score.smape == 0
    assert selection.ranked[3].candidate.name == "seasonal-naive"
    assert len(selection.ranked) == len(default_candidates()) == 6
    smapes = [r.score.smape for r in selection.ranked]
    assert smapes == sorted(smapes)
    refused("no_candidates", lambda: select_model(weekly, []))
    dup = [default_candidates()[0], default_candidates()[0]]
    refused("duplicate_candidate", lambda: select_model(weekly, dup))
