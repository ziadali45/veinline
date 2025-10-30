"""Advanced demand forecasting: Holt-Winters, exact by construction.

Additive exponential smoothing (level/trend/seasonal) over daily
issued units, every state a Fraction; intervals from exact residual
variance; holiday/event adjustments on named future days.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from veinline.failures import reject
from veinline.forecasting import (
    MAX_HORIZON_DAYS,
    DemandPoint,
    checked_points,
    exponential_smoothing,
    moving_average,
)
from veinline.inventory_opt import ceil_sqrt
from veinline.validation import ParseableEnum, require_int_range, require_text

MAX_PERIOD_DAYS = 31
MAX_SMAPE = Fraction(2)
# Two-sided confidence levels, tabulated z; others refuse, never interpolate.
CONFIDENCE_Z: dict[Fraction, Fraction] = {
    Fraction(80, 100): Fraction(12816, 10000), Fraction(90, 100): Fraction(16449, 10000),
    Fraction(95, 100): Fraction(196, 100), Fraction(99, 100): Fraction(25758, 10000),
}


def _weight(value: Fraction, field: str, *, positive: bool) -> Fraction:
    low_ok = value > 0 if positive else value >= 0
    if not isinstance(value, Fraction) or not low_ok or value > 1:
        bound = "(0, 1]" if positive else "[0, 1]"
        reject(f"{field} must be a fraction in {bound}", f"bad_{field}")
    return value


@dataclass(frozen=True)
class SmoothingParams:
    """Holt-Winters weights and seasonal period, validated whole."""

    alpha: Fraction = Fraction(3, 10)  # level weight on the newest day
    beta: Fraction = Fraction(1, 10)  # trend weight
    gamma: Fraction = Fraction(3, 10)  # seasonal weight
    period: int = 7

    def __post_init__(self) -> None:
        _weight(self.alpha, "alpha", positive=True)
        _weight(self.beta, "beta", positive=False)
        _weight(self.gamma, "gamma", positive=False)
        require_int_range(self.period, "period", minimum=2, maximum=MAX_PERIOD_DAYS)


@dataclass(frozen=True)
class EventAdjustment:
    """Named future day scaled by ``factor`` then shifted ``additive``.

    ``1/2`` a quiet holiday, ``3/2`` a surge, ``0`` a closure; the
    adjusted point floors at zero, base kept beside it.
    """

    day: date
    name: str
    factor: Fraction = Fraction(1)
    additive: Fraction = Fraction(0)

    def __post_init__(self) -> None:
        require_text(self.name, "event_name")
        if not isinstance(self.factor, Fraction) or self.factor < 0:
            reject("event factor must be a non-negative fraction", "bad_event_factor")
        if not isinstance(self.additive, Fraction):
            reject("event additive must be a fraction", "bad_event_additive")


@dataclass(frozen=True)
class HoltWintersFit:
    """Fitted state: seasonal indices ordered from the next day on."""

    params: SmoothingParams
    level: Fraction
    trend: Fraction
    seasonal: tuple[Fraction, ...]  # ordered from the next day on
    residuals: tuple[Fraction, ...]
    residual_mean: Fraction
    residual_variance: Fraction
    history_days: int
    last_day: date


@dataclass(frozen=True)
class ForecastPoint:
    day: date
    step: int
    base: Fraction
    point: Fraction
    lower: Fraction
    upper: Fraction
    half_width: Fraction
    event_name: str = ""
    event_factor: Fraction = Fraction(1)
    event_additive: Fraction = Fraction(0)


def seasonal_indices(points: Sequence[DemandPoint], period: int) -> tuple[Fraction, ...]:
    """Additive seasonal indices by position, normalised to sum zero."""
    series = checked_points(points)
    span = require_int_range(period, "period", minimum=2, maximum=MAX_PERIOD_DAYS)
    if len(series) < span:
        reject(f"seasonal indices need at least {span} days", "insufficient_history")
    overall = Fraction(sum(p.units for p in series), len(series))
    raw = []
    for position in range(span):
        cell = [p.units for index, p in enumerate(series) if index % span == position]
        raw.append(Fraction(sum(cell), len(cell)) - overall)
    tilt = sum(raw, Fraction(0)) / span
    return tuple(index - tilt for index in raw)


def fit_holt_winters(points: Sequence[DemandPoint],
                     params: SmoothingParams = SmoothingParams()) -> HoltWintersFit:
    """Fit additive Holt-Winters; needs two full seasons to start."""
    series = checked_points(points)
    period = params.period
    if len(series) < 2 * period:
        reject(f"Holt-Winters needs {2 * period} days for period {period}",
               "insufficient_history")
    first = [p.units for p in series[:period]]
    second = [p.units for p in series[period:2 * period]]
    level = Fraction(sum(first), period)
    trend = (Fraction(sum(second), period) - level) / period
    seasonal = [Fraction(units) - level for units in first]
    residuals: list[Fraction] = []
    for index in range(period, len(series)):
        slot = index % period
        expected = level + trend + seasonal[slot]
        residuals.append(series[index].units - expected)
        new_level = (params.alpha * (series[index].units - seasonal[slot])
                     + (1 - params.alpha) * (level + trend))
        new_seasonal = (params.gamma * (series[index].units - level - trend)
                        + (1 - params.gamma) * seasonal[slot])
        trend = params.beta * (new_level - level) + (1 - params.beta) * trend
        level, seasonal[slot] = new_level, new_seasonal
    mean = sum(residuals, Fraction(0)) / len(residuals)
    variance = sum((r * r for r in residuals), Fraction(0)) / len(residuals) - mean * mean
    rotated = tuple(seasonal[(len(series) + offset) % period] for offset in range(period))
    return HoltWintersFit(params, level, trend, rotated, tuple(residuals), mean,
                          variance, len(series), series[-1].day)


def confidence_z(confidence: Fraction) -> Fraction:
    """Exact tabulated z for a two-sided ``confidence`` level."""
    if not isinstance(confidence, Fraction) or confidence not in CONFIDENCE_Z:
        known = ", ".join(str(level) for level in sorted(CONFIDENCE_Z))
        reject(f"confidence {confidence} is not tabulated; choose one of {known}",
               "unknown_confidence")
    return CONFIDENCE_Z[confidence]


def forecast_points(fit: HoltWintersFit, horizon_days: int, *,
                    confidence: Fraction = Fraction(95, 100),
                    events: Sequence[EventAdjustment] = ()) -> tuple[ForecastPoint, ...]:
    """Horizon forecasts; half-width at step h is the exact ceiling
    of ``z * sqrt(residual_variance * h)`` whole units, scaled by any
    event factor; lower bound floors at zero, stray events refuse."""
    horizon = require_int_range(horizon_days, "horizon_days", minimum=1,
                                maximum=MAX_HORIZON_DAYS)
    z = confidence_z(confidence)
    by_day: dict[date, EventAdjustment] = {}
    for event in events:
        if event.day in by_day:
            reject(f"duplicate event adjustment for {event.day}", "duplicate_event_day")
        by_day[event.day] = event
    days = [fit.last_day + timedelta(days=step) for step in range(1, horizon + 1)]
    stray = sorted(set(by_day) - set(days))
    if stray:
        reject(f"event day {stray[0]} is outside the forecast horizon",
               "event_outside_horizon")
    points = []
    for step, day in enumerate(days, start=1):
        base = fit.level + step * fit.trend + fit.seasonal[(step - 1) % fit.params.period]
        found = by_day.get(day)
        factor = found.factor if found else Fraction(1)
        additive = found.additive if found else Fraction(0)
        point = max(Fraction(0), base * factor + additive)
        half = ceil_sqrt(z * z * fit.residual_variance * step) * factor
        points.append(ForecastPoint(
            day, step, base, point, max(Fraction(0), point - half), point + half,
            half, found.name if found else "", factor, additive))
    return tuple(points)


@dataclass(frozen=True)
class Accuracy:
    """Exact backtest accuracy; MAPE skips zero-demand days."""

    days: int
    mae: Fraction
    mse: Fraction
    mape: Fraction | None
    mape_days: int
    smape: Fraction  # 0..2; a 0-vs-0 day contributes 0
    bias: Fraction  # mean(predicted - actual); positive over-forecasts
    total_actual: int
    total_predicted: Fraction


def accuracy(actual: Sequence[int], predicted: Sequence[Fraction]) -> Accuracy:
    """MAE/MSE/MAPE/sMAPE/bias of ``predicted`` against ``actual``."""
    if not actual or len(actual) != len(predicted):
        reject("accuracy needs equal non-empty actual/predicted series", "bad_accuracy_series")
    errors = []
    for units, forecast in zip(actual, predicted, strict=True):
        if isinstance(units, bool) or not isinstance(units, int) or units < 0:
            reject("actual demand must be whole units >= 0", "bad_actual_units")
        if not isinstance(forecast, Fraction) or forecast < 0:
            reject("predicted demand must be a non-negative fraction", "bad_prediction")
        errors.append(forecast - units)
    count = len(actual)
    mape_terms = [abs(e) / a for a, e in zip(actual, errors, strict=True) if a > 0]
    smape = sum((2 * abs(e) / (a + p) if a + p else Fraction(0)
                 for a, p, e in zip(actual, predicted, errors, strict=True)),
                Fraction(0)) / count
    return Accuracy(count, sum((abs(e) for e in errors), Fraction(0)) / count,
                    sum((e * e for e in errors), Fraction(0)) / count,
                    sum(mape_terms, Fraction(0)) / len(mape_terms) if mape_terms else None,
                    len(mape_terms), smape, sum(errors, Fraction(0)) / count,
                    sum(actual), sum(predicted, Fraction(0)))


def poor_accuracy(score: Accuracy, threshold: Fraction = Fraction(1, 2)) -> bool:
    """True when sMAPE exceeds ``threshold`` (default 50%)."""
    if not isinstance(threshold, Fraction) or not 0 <= threshold <= MAX_SMAPE:
        reject("poor-accuracy threshold must be a fraction in [0, 2]", "bad_smape_threshold")
    return score.smape > threshold


class CandidateKind(ParseableEnum):
    HOLT_WINTERS = "holt_winters"
    SEASONAL_NAIVE = "seasonal_naive"
    MOVING_AVERAGE = "moving_average"
    EXPONENTIAL = "exponential"


@dataclass(frozen=True)
class ModelCandidate:
    """One selectable model; params carry period/weights for all kinds."""

    name: str
    kind: CandidateKind
    params: SmoothingParams = SmoothingParams()

    def __post_init__(self) -> None:
        require_text(self.name, "candidate_name")


def default_candidates(period: int = 7) -> tuple[ModelCandidate, ...]:
    """The standing candidate set model selection ranks."""
    def hw(name: str, alpha: Fraction, beta: Fraction, gamma: Fraction) -> ModelCandidate:
        return ModelCandidate(name, CandidateKind.HOLT_WINTERS,
                              SmoothingParams(alpha, beta, gamma, period))
    plain = SmoothingParams(period=period)
    return (hw("holt-winters", Fraction(3, 10), Fraction(1, 10), Fraction(3, 10)),
            hw("holt-winters-responsive", Fraction(1, 2), Fraction(1, 5), Fraction(1, 2)),
            hw("holt-winters-stable", Fraction(1, 10), Fraction(1, 20), Fraction(1, 10)),
            ModelCandidate("seasonal-naive", CandidateKind.SEASONAL_NAIVE, plain),
            ModelCandidate("moving-average", CandidateKind.MOVING_AVERAGE, plain),
            ModelCandidate("exponential", CandidateKind.EXPONENTIAL, plain))


@dataclass(frozen=True)
class BacktestResult:
    candidate: ModelCandidate
    holdout_days: int
    score: Accuracy
    days: tuple[date, ...]
    actuals: tuple[int, ...]
    predictions: tuple[Fraction, ...]


@dataclass(frozen=True)
class ModelSelection:
    chosen: BacktestResult
    ranked: tuple[BacktestResult, ...]


def _predict_one(candidate: ModelCandidate, train: tuple[DemandPoint, ...]) -> Fraction:
    period = candidate.params.period
    if candidate.kind is CandidateKind.HOLT_WINTERS:
        return forecast_points(fit_holt_winters(train, candidate.params), 1)[0].point
    if candidate.kind is CandidateKind.SEASONAL_NAIVE:
        return Fraction(train[-period].units)
    if candidate.kind is CandidateKind.MOVING_AVERAGE:
        return moving_average(train, period)
    return exponential_smoothing(train, candidate.params.alpha)


def backtest(points: Sequence[DemandPoint], candidate: ModelCandidate,
             holdout_days: int = 7) -> BacktestResult:
    """Expanding-window one-step backtest over the last holdout days.

    Each holdout day is forecast from only the days before it, so no
    candidate ever sees the day it is judged on.
    """
    series = checked_points(points)
    holdout = require_int_range(holdout_days, "holdout_days", minimum=1, maximum=90)
    minimum = (2 if candidate.kind is CandidateKind.HOLT_WINTERS else 1)
    needed = minimum * candidate.params.period + holdout
    if len(series) < needed:
        reject(f"backtest of {candidate.name} needs {needed} days, got {len(series)}",
               "insufficient_history")
    predictions = tuple(_predict_one(candidate, series[:index])
                        for index in range(len(series) - holdout, len(series)))
    actuals = tuple(point.units for point in series[-holdout:])
    days = tuple(point.day for point in series[-holdout:])
    return BacktestResult(candidate, holdout, accuracy(actuals, predictions),
                          days, actuals, predictions)


def select_model(points: Sequence[DemandPoint],
                 candidates: Sequence[ModelCandidate] | None = None,
                 holdout_days: int = 7) -> ModelSelection:
    """Rank candidates by backtest: sMAPE, MAPE, |bias|, then name."""
    pool = default_candidates() if candidates is None else tuple(candidates)
    if not pool:
        reject("model selection needs at least one candidate", "no_candidates")
    if len({candidate.name for candidate in pool}) != len(pool):
        reject("candidate names must be unique", "duplicate_candidate")
    ranked = tuple(sorted(
        (backtest(points, candidate, holdout_days) for candidate in pool),
        key=lambda r: (r.score.smape, r.score.mape is None, r.score.mape or Fraction(0),
                       abs(r.score.bias), r.candidate.name)))
    return ModelSelection(ranked[0], ranked)
