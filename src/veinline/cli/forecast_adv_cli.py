"""Advanced forecasting commands: fit, backtest, predict.

``fit`` records a Holt-Winters model run for one cell (``--select``
chooses by backtest instead), ``backtest`` ranks every candidate and
records the winner; both exit 1 with payload when backtest sMAPE
exceeds ``--max-smape`` percent. ``predict`` is a read replaying a
stored run with intervals and holiday/event adjustments, exiting 1
when that run was poor. Fractions are exact; bad input exits 2.
"""

from __future__ import annotations

import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import TextIO

from veinline import forecast_adv_store as adv_store
from veinline.blood import BloodGroup, ComponentType
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.forecast_adv import EventAdjustment, SmoothingParams
from veinline.records import render_values
from veinline.store import Store

_fraction = cli.decimal_fraction_payload


def _exact(text: str, field: str) -> Fraction:
    """Parse ``3/10`` or ``0.3`` exactly; refuse anything else."""
    try:
        return Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"{field} {text!r} is not an exact fraction", f"bad_{field}")


def _percent(text: str, field: str) -> Fraction:
    try:
        percent = Decimal(text.strip())
    except InvalidOperation:
        percent = Decimal("NaN")
    if not percent.is_finite():
        reject(f"{field} {text!r} is not a percent", f"bad_{field}")
    return Fraction(percent) / 100


def _event(text: str) -> EventAdjustment:
    """``2026-12-25:holiday=1/2`` (name optional) as an adjustment."""
    left, separator, factor = text.partition("=")
    day_text, colon, name = left.partition(":")
    try:
        day = date.fromisoformat(day_text.strip())
    except ValueError:
        reject(f"event day {day_text!r} is not an ISO date", "bad_event_day")
    if not separator:
        reject(f"event {text!r} needs DATE[:NAME]=FACTOR", "bad_event")
    return EventAdjustment(day, name.strip() if colon else "adjustment",
                           _exact(factor, "event_factor"))


def _cell_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--id", required=True, help="unique model run identifier")
    cli.add_component_type_argument(parser, required=True)
    parser.add_argument("--blood-group", required=True)
    parser.add_argument("--history-days", type=int,
                        default=adv_store.DEFAULT_HISTORY_DAYS)
    parser.add_argument("--period", type=int, default=7,
                        help="seasonal period in days (7 = weekday shape)")
    parser.add_argument("--holdout-days", type=int,
                        default=adv_store.DEFAULT_HOLDOUT_DAYS)
    parser.add_argument("--max-smape", default="50",
                        help="poor-accuracy sMAPE threshold, percent")
    cli.add_mutation_arguments(parser)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "forecast-adv", "Holt-Winters forecasting, backtest, predict")
    fit = commands.add_parser("fit", help="fit and record a model; exit 1 if poor")
    _cell_arguments(fit)
    fit.add_argument("--alpha", default="3/10", help="level weight, exact fraction")
    fit.add_argument("--beta", default="1/10", help="trend weight, exact fraction")
    fit.add_argument("--gamma", default="3/10", help="seasonal weight, exact fraction")
    fit.add_argument("--select", action="store_true",
                     help="choose the model by backtest instead of the given weights")
    backtest = commands.add_parser(
        "backtest", help="rank candidates by backtest; exit 1 if poor")
    _cell_arguments(backtest)
    predict = commands.add_parser("predict", help="forecast from a stored run")
    predict.add_argument("model_id")
    predict.add_argument("--horizon-days", type=int, default=7)
    predict.add_argument("--confidence", default="95",
                         help="tabulated percent: 80, 90, 95, 99")
    predict.add_argument("--event", action="append", default=[],
                         help="DATE[:NAME]=FACTOR, repeatable; 1/2 holiday, 3/2 surge")


def _model_payload(result: adv_store.ModelAssessment) -> dict[str, object]:
    record, score = result.record, result.score
    return {
        "model": render_values(
            record, alpha=_fraction(record.alpha), beta=_fraction(record.beta),
            gamma=_fraction(record.gamma), level=_fraction(record.level),
            trend=_fraction(record.trend),
            seasonal_indices=[_fraction(Fraction(i)) for i in record.seasonal_indices],
            residual_mean=_fraction(record.residual_mean),
            residual_variance=_fraction(record.residual_variance),
            mae=_fraction(record.mae), smape=_fraction(record.smape),
            bias=_fraction(record.bias), mape=_fraction(record.mape),
            poor_threshold=_fraction(record.poor_threshold)),
        "accuracy": {"days": score.days, "mae": _fraction(score.mae),
                     "mse": _fraction(score.mse), "mape": _fraction(score.mape),
                     "mape_days": score.mape_days, "smape": _fraction(score.smape),
                     "bias": _fraction(score.bias), "total_actual": score.total_actual,
                     "total_predicted": _fraction(score.total_predicted)},
        "candidates": [render_values(c, mae=_fraction(c.mae), smape=_fraction(c.smape),
                                     bias=_fraction(c.bias), mape=_fraction(c.mape))
                       for c in result.candidates],
        "poor": record.poor,
    }


def _emit_model(args: argparse.Namespace, result: adv_store.ModelAssessment,
                out: TextIO) -> int:
    record = result.record
    text = (f"{record.model_id}\t{record.kind}\t"
            f"{record.component_type.value}/{record.blood_group.value}"
            f"\t{record.selected_model}\tlevel {record.level}\ttrend {record.trend}"
            f"\tsmape {record.smape}\tbias {record.bias}"
            f"\t{'poor_accuracy' if record.poor else 'accuracy_ok'}")
    cli.emit(args, _model_payload(result), text, out)
    return 1 if record.poor else 0


def _fit(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    params = SmoothingParams(_exact(args.alpha, "alpha"), _exact(args.beta, "beta"),
                             _exact(args.gamma, "gamma"), args.period)
    result = adv_store.ForecastAdvStore(store).fit_model(
        args.id, ComponentType.parse(args.component_type),
        BloodGroup.parse(args.blood_group), at=cli.at_moment(args),
        history_days=args.history_days, params=params,
        holdout_days=args.holdout_days,
        poor_threshold=_percent(args.max_smape, "max_smape"),
        select=args.select, notes=args.notes, actor=args.actor)
    return _emit_model(args, result, out)


def _backtest(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = adv_store.ForecastAdvStore(store).backtest_model(
        args.id, ComponentType.parse(args.component_type),
        BloodGroup.parse(args.blood_group), at=cli.at_moment(args),
        history_days=args.history_days, period=args.period,
        holdout_days=args.holdout_days,
        poor_threshold=_percent(args.max_smape, "max_smape"),
        notes=args.notes, actor=args.actor)
    return _emit_model(args, result, out)


def _predict(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = adv_store.ForecastAdvStore(store).predict(
        args.model_id, args.horizon_days,
        confidence=_percent(args.confidence, "confidence"),
        events=tuple(_event(text) for text in args.event))
    record = result.record
    payload: dict[str, object] = {
        "model_id": record.model_id, "selected_model": record.selected_model,
        "component_type": record.component_type.value,
        "blood_group": record.blood_group.value,
        "history_end": record.history_end.isoformat(),
        "smape": _fraction(record.smape), "poor": record.poor,
        "points": [{"day": p.day.isoformat(), "step": p.step,
                    "base": _fraction(p.base), "point": _fraction(p.point),
                    "lower": _fraction(p.lower), "upper": _fraction(p.upper),
                    "half_width": _fraction(p.half_width),
                    "event_name": p.event_name,
                    "event_factor": _fraction(p.event_factor),
                    "event_additive": _fraction(p.event_additive)}
                   for p in result.points],
    }
    lines = [f"{p.day.isoformat()}\tpoint {p.point}\t[{p.lower}, {p.upper}]"
             + (f"\t{p.event_name} x{p.event_factor}" if p.event_name else "")
             for p in result.points]
    if record.poor:
        lines.append(f"poor_accuracy\tsmape {record.smape}")
    cli.emit(args, payload, "\n".join(lines), out)
    return 1 if record.poor else 0


AREA = cli.DbArea("forecast-adv", register, cli.area_run(
    {"fit": _fit, "backtest": _backtest, "predict": _predict},
    "forecast-adv_command"))
