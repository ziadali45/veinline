"""Persistence for advanced forecasting model runs.

A recorded run freezes one cell's demand history window, the fitted
state (level/trend/seasonal indices as exact text), and the
expanding-window backtest accuracy that judges it, beside the
candidate scores when model selection ran. ``predict`` replays the
stored state, never a refit, so a forecast always names the run it
came from. Every write carries actor and audit in one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.forecast_adv import (
    Accuracy,
    BacktestResult,
    CandidateKind,
    EventAdjustment,
    ForecastPoint,
    HoltWintersFit,
    ModelCandidate,
    SmoothingParams,
    backtest,
    default_candidates,
    fit_holt_winters,
    forecast_points,
    poor_accuracy,
    select_model,
)
from veinline.forecasting import DemandPoint, exponential_smoothing, moving_average
from veinline.reporting_store import ReportingStore
from veinline.repository import Repository
from veinline.validation import cleaned_record, require_identifier

DEFAULT_HISTORY_DAYS, DEFAULT_HOLDOUT_DAYS = 56, 7
DEFAULT_POOR_THRESHOLD = Fraction(1, 2)


@dataclass(frozen=True, kw_only=True)
class ModelRecord:
    """One recorded model run; fractions exact text in the schema."""

    model_id: str
    kind: str  # fit | backtest
    component_type: ComponentType
    blood_group: BloodGroup
    history_days: int
    period: int
    holdout_days: int
    alpha: Fraction
    beta: Fraction
    gamma: Fraction
    level: Fraction
    trend: Fraction
    seasonal_indices: tuple[str, ...]
    residual_mean: Fraction
    residual_variance: Fraction
    mae: Fraction
    smape: Fraction
    bias: Fraction
    mape: Fraction | None
    mape_days: int
    poor_threshold: Fraction
    poor: bool
    selected_model: str
    history_start: date
    history_end: date
    recorded_at: datetime
    actor: str
    notes: str = ""


@dataclass(frozen=True, kw_only=True)
class CandidateRecord:
    model_id: str
    rank: int
    candidate_name: str
    candidate_kind: CandidateKind
    mae: Fraction
    smape: Fraction
    bias: Fraction
    mape: Fraction | None


@dataclass(frozen=True)
class ModelAssessment:
    record: ModelRecord
    fit: HoltWintersFit
    score: Accuracy
    candidates: tuple[CandidateRecord, ...]


@dataclass(frozen=True)
class PredictionAssessment:
    record: ModelRecord
    points: tuple[ForecastPoint, ...]


def _state(candidate: ModelCandidate, points: tuple[DemandPoint, ...],
           result: BacktestResult) -> HoltWintersFit:
    """Unified level/trend/seasonal state for any candidate kind.

    Benchmarks fold into the same shape ``forecast_points`` reads:
    moving-average/exponential as a flat level, seasonal-naive as
    zero level with last season's units as its indices. Residuals
    for benchmarks are their backtest errors.
    """
    if candidate.kind is CandidateKind.HOLT_WINTERS:
        return fit_holt_winters(points, candidate.params)
    period = candidate.params.period
    errors = tuple(p - a for p, a in zip(result.predictions, result.actuals, strict=True))
    mean = sum(errors, Fraction(0)) / len(errors)
    variance = sum((e * e for e in errors), Fraction(0)) / len(errors) - mean * mean
    if candidate.kind is CandidateKind.SEASONAL_NAIVE:
        level, seasonal = Fraction(0), tuple(Fraction(p.units) for p in points[-period:])
    elif candidate.kind is CandidateKind.MOVING_AVERAGE:
        level, seasonal = moving_average(points, period), (Fraction(0),) * period
    else:
        level = exponential_smoothing(points, candidate.params.alpha)
        seasonal = (Fraction(0),) * period
    return HoltWintersFit(candidate.params, level, Fraction(0), seasonal, errors,
                          mean, variance, len(points), points[-1].day)


class ForecastAdvStore(Repository):
    """Model runs, candidate scores, and stored-state prediction."""

    def fit_model(self, model_id: str, component_type: ComponentType,
                  blood_group: BloodGroup, *, at: datetime,
                  history_days: int = DEFAULT_HISTORY_DAYS,
                  params: SmoothingParams | None = None,
                  holdout_days: int = DEFAULT_HOLDOUT_DAYS,
                  poor_threshold: Fraction = DEFAULT_POOR_THRESHOLD,
                  select: bool = False, notes: str = "",
                  actor: str) -> ModelAssessment:
        """Fit (or, with ``select``, choose by backtest) and record."""
        return self._record("fit", model_id, component_type, blood_group, at=at,
                            history_days=history_days,
                            params=params or SmoothingParams(),
                            holdout_days=holdout_days, poor_threshold=poor_threshold,
                            select=select, notes=notes, actor=actor)

    def backtest_model(self, model_id: str, component_type: ComponentType,
                       blood_group: BloodGroup, *, at: datetime,
                       history_days: int = DEFAULT_HISTORY_DAYS, period: int = 7,
                       holdout_days: int = DEFAULT_HOLDOUT_DAYS,
                       poor_threshold: Fraction = DEFAULT_POOR_THRESHOLD,
                       notes: str = "", actor: str) -> ModelAssessment:
        """Rank every candidate by backtest and record the winner."""
        return self._record("backtest", model_id, component_type, blood_group, at=at,
                            history_days=history_days,
                            params=SmoothingParams(period=period),
                            holdout_days=holdout_days, poor_threshold=poor_threshold,
                            select=True, notes=notes, actor=actor)

    def _record(self, kind: str, model_id: str, component_type: ComponentType,
                blood_group: BloodGroup, *, at: datetime, history_days: int,
                params: SmoothingParams, holdout_days: int,
                poor_threshold: Fraction, select: bool, notes: str,
                actor: str) -> ModelAssessment:
        with self._write(actor, at) as recorder:
            self._require_new("forecast_adv_models", model_id, "duplicate_model")
            series = ReportingStore(self._store).demand_series(
                component_type, blood_group, now=at, history_days=history_days)
            points = series.points
            if select:
                selection = select_model(points, default_candidates(params.period),
                                         holdout_days)
                ranked, chosen = selection.ranked, selection.chosen
            else:
                candidate = ModelCandidate("holt-winters", CandidateKind.HOLT_WINTERS,
                                           params)
                chosen = backtest(points, candidate, holdout_days)
                ranked = (chosen,)
            fit = _state(chosen.candidate, points, chosen)
            score = chosen.score
            record = cleaned_record(ModelRecord(
                model_id=model_id, kind=kind, component_type=component_type,
                blood_group=blood_group, history_days=history_days,
                period=params.period, holdout_days=holdout_days,
                alpha=chosen.candidate.params.alpha, beta=chosen.candidate.params.beta,
                gamma=chosen.candidate.params.gamma, level=fit.level, trend=fit.trend,
                seasonal_indices=tuple(str(index) for index in fit.seasonal),
                residual_mean=fit.residual_mean,
                residual_variance=fit.residual_variance, mae=score.mae,
                smape=score.smape, bias=score.bias, mape=score.mape,
                mape_days=score.mape_days, poor_threshold=poor_threshold,
                poor=poor_accuracy(score, poor_threshold),
                selected_model=chosen.candidate.name,
                history_start=points[0].day, history_end=points[-1].day,
                recorded_at=at, actor=recorder, notes=notes),
                model_id=require_identifier)
            self._insert("forecast_adv_models", record)
            candidates = tuple(CandidateRecord(
                model_id=record.model_id, rank=rank,
                candidate_name=result.candidate.name,
                candidate_kind=result.candidate.kind, mae=result.score.mae,
                smape=result.score.smape, bias=result.score.bias,
                mape=result.score.mape)
                for rank, result in enumerate(ranked, start=1))
            for candidate_record in candidates:
                self._insert("forecast_adv_candidates", candidate_record)
            detail = (f"{component_type.value}/{blood_group.value} "
                      f"{chosen.candidate.name} smape {score.smape} "
                      f"bias {score.bias} poor {record.poor}")
            self._audit_event(recorder, f"forecast_adv.{kind}", record.model_id, detail)
        return ModelAssessment(record, fit, score, candidates)

    def get_model(self, model_id: str) -> ModelRecord:
        return self._get("forecast_adv_models", model_id, "model_not_found", ModelRecord)

    def list_models(self, *, component_type: ComponentType | None = None,
                    blood_group: BloodGroup | None = None, limit: int = 100,
                    offset: int = 0) -> tuple[ModelRecord, ...]:
        return self._page("forecast_adv_models",
                          {"component_type": component_type, "blood_group": blood_group},
                          "recorded_at, model_id", ModelRecord,
                          limit=limit, offset=offset)

    def list_candidates(self, model_id: str) -> tuple[CandidateRecord, ...]:
        self.get_model(model_id)
        return self._query_records(
            CandidateRecord,
            "SELECT * FROM forecast_adv_candidates WHERE model_id = ? ORDER BY rank",
            (model_id,))

    def predict(self, model_id: str, horizon_days: int = 7, *,
                confidence: Fraction = Fraction(95, 100),
                events: tuple[EventAdjustment, ...] = ()) -> PredictionAssessment:
        """Forecast from the stored state of ``model_id``; a pure read."""
        record = self.get_model(model_id)
        fit = HoltWintersFit(
            SmoothingParams(record.alpha, record.beta, record.gamma, record.period),
            record.level, record.trend,
            tuple(Fraction(index) for index in record.seasonal_indices), (),
            record.residual_mean, record.residual_variance, record.history_days,
            record.history_end)
        return PredictionAssessment(
            record, forecast_points(fit, horizon_days, confidence=confidence,
                                    events=events))
