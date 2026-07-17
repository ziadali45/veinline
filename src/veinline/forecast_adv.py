"""Forecast accuracy, backtesting, and model selection.

Holt-Winters fitting lives in veinline.forecast_holt_winters and is
re-exported here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction

from veinline.failures import reject
from veinline.forecast_holt_winters import (
    DEFAULT_CONFIDENCE,
    MAX_PERIOD_DAYS,
    EventAdjustment,
    ForecastPoint,
    HoltWintersFit,
    SmoothingParams,
    confidence_z,
    fit_holt_winters,
    forecast_points,
    seasonal_indices,
)
from veinline.forecasting import (
    DemandPoint,
    checked_points,
    exponential_smoothing,
    moving_average,
)
from veinline.validation import ParseableEnum, require_int_range, require_text

__all__ = [
    "DEFAULT_CONFIDENCE",
    "MAX_PERIOD_DAYS",
    "MAX_SMAPE",
    "Accuracy",
    "BacktestResult",
    "CandidateKind",
    "EventAdjustment",
    "ForecastPoint",
    "HoltWintersFit",
    "ModelCandidate",
    "ModelSelection",
    "ScoreFields",
    "SmoothingParams",
    "accuracy",
    "backtest",
    "confidence_z",
    "default_candidates",
    "fit_holt_winters",
    "forecast_points",
    "poor_accuracy",
    "seasonal_indices",
    "select_model",
]

MAX_SMAPE = Fraction(2)

@dataclass(frozen=True, kw_only=True)
class ScoreFields:
    """Accuracy rates a backtest, model run, and candidate all carry.

    ``smape`` is 0..2 (a 0-forecast of a 0 day contributes 0);
    ``bias`` is mean(predicted - actual), positive over-forecasting.
    """

    mae: Fraction
    smape: Fraction
    bias: Fraction
    mape: Fraction | None


@dataclass(frozen=True, kw_only=True)
class Accuracy(ScoreFields):
    """Exact backtest accuracy; MAPE skips zero-demand days."""

    days: int
    mse: Fraction
    mape_days: int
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
    return Accuracy(days=count, mse=sum((e * e for e in errors), Fraction(0)) / count,
                    mape_days=len(mape_terms), total_actual=sum(actual),
                    total_predicted=sum(predicted, Fraction(0)),
                    mae=sum((abs(e) for e in errors), Fraction(0)) / count,
                    smape=smape, bias=sum(errors, Fraction(0)) / count,
                    mape=(sum(mape_terms, Fraction(0)) / len(mape_terms)
                          if mape_terms else None))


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
    params: SmoothingParams = field(default_factory=SmoothingParams)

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
    history = checked_points(points)
    holdout = require_int_range(holdout_days, "holdout_days", minimum=1, maximum=90)
    minimum = (2 if candidate.kind is CandidateKind.HOLT_WINTERS else 1)
    needed = minimum * candidate.params.period + holdout
    if len(history) < needed:
        reject(f"backtest of {candidate.name} needs {needed} days, got {len(history)}",
               "insufficient_history")
    predictions = tuple(_predict_one(candidate, history[:index])
                        for index in range(len(history) - holdout, len(history)))
    actuals = tuple(point.units for point in history[-holdout:])
    days = tuple(point.day for point in history[-holdout:])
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
