"""Laboratory QC commands: lots, runs, status, Levey-Jennings chart.

Exit codes follow the verdict: recording a run, asking for status,
or printing a chart exits 0 when QC accepts and 1 with the full
payload when the latest verdict is a warning or a rejection, so a
scheduled ``qc status`` alerts on the exit code alone. Unusable
input (unknown lot, unparseable number, expired material) is exit 2
or a state conflict through the shared typed errors. Numbers are
exact: decimals print as decimal text and z-scores/statistics as an
exact fraction beside a decimal rounded to six places.
"""

from __future__ import annotations

import argparse
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction
from typing import TextIO

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_notes_argument,
    add_page_arguments,
    area_run,
    at_moment,
    emit,
    emit_listing,
    log,
    moment_or_now,
    on_date,
)
from veinline.lab_qc import (
    LeveyJenningsSummary,
    QcEvaluation,
    QcLevel,
    QcLot,
    QcRun,
    QcVerdict,
    decimal_text,
    parse_qc_decimal,
)
from veinline.lab_qc_store import LabQcStore, QcChartPoint, QcLevelStatus, QcTestStatus
from veinline.store import Store
from veinline.testing import TestCode
from veinline.timeutil import parse_date
from veinline.validation import validate_page


def _fraction_payload(value: Fraction | None) -> dict[str, object] | None:
    if value is None:
        return None
    with localcontext() as context:
        context.prec = 28
        rounded = (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return {"fraction": str(value), "numerator": value.numerator,
            "denominator": value.denominator, "decimal": decimal_text(rounded)}


def _decimal_payload(value: Decimal | None) -> str | None:
    if value is None:
        return None
    with localcontext() as context:
        context.prec = 28
        rounded = value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return decimal_text(rounded)


def _lot_payload(lot: QcLot, on: date | None = None) -> dict[str, object]:
    payload: dict[str, object] = {
        "lot_id": lot.lot_id, "test_code": lot.test_code.value, "level": lot.level.value,
        "lot_number": lot.lot_number, "target_mean": decimal_text(lot.target_mean),
        "target_sd": decimal_text(lot.target_sd), "unit": lot.unit,
        "expiry_date": lot.expiry_date.isoformat(), "notes": lot.notes}
    if on is not None:
        payload["expired"] = lot.is_expired_on(on)
    return payload


def _lot_line(lot: QcLot, on: date) -> str:
    state = "\texpired" if lot.is_expired_on(on) else ""
    return (f"{lot.lot_id}\t{lot.test_code.value}\t{lot.level.value}\t{lot.lot_number}"
            f"\tmean {decimal_text(lot.target_mean)} sd {decimal_text(lot.target_sd)} "
            f"{lot.unit}\texpires {lot.expiry_date.isoformat()}{state}")


def _run_payload(run: QcRun) -> dict[str, object]:
    return {"run_id": run.run_id, "lot_id": run.lot_id, "value": decimal_text(run.value),
            "performed_at": run.performed_at.isoformat(), "performed_by": run.performed_by,
            "notes": run.notes}


def _evaluation_payload(evaluation: QcEvaluation) -> dict[str, object]:
    return {"verdict": evaluation.verdict.value, "rules": list(evaluation.rules),
            "z": _fraction_payload(evaluation.z)}


def _point_payload(point: QcChartPoint) -> dict[str, object]:
    return {**_run_payload(point.run), **_evaluation_payload(point.evaluation)}


def _point_line(point: QcChartPoint) -> str:
    rules = ",".join(point.evaluation.rules) or "-"
    z = _fraction_payload(point.z)
    return (f"{point.run.run_id}\t{point.run.performed_at.isoformat()}"
            f"\tvalue {decimal_text(point.run.value)}\tz {z['decimal'] if z else '-'}"
            f"\t{point.evaluation.verdict.value}\trules {rules}")


def register(sub: SubParsers) -> None:
    qc = sub.add_parser("qc", help="laboratory QC lots, Westgard runs, chart summary")
    commands = qc.add_subparsers(dest="qc_command", required=True)
    lot_add = commands.add_parser("lot-add", help="book QC material in by lot")
    lot_add.add_argument("--id", required=True, help="unique QC lot identifier")
    lot_add.add_argument("--test", required=True, help="panel test code the material watches")
    lot_add.add_argument("--level", required=True, help="low, normal, or high")
    lot_add.add_argument("--lot-number", required=True, help="manufacturer lot number")
    lot_add.add_argument("--target-mean", required=True, help="assigned mean, exact decimal")
    lot_add.add_argument("--target-sd", required=True, help="assigned SD, exact decimal")
    lot_add.add_argument("--unit", required=True, help="reading unit, e.g. S/CO or g/L")
    lot_add.add_argument("--expiry", required=True, help="expiry date, YYYY-MM-DD")
    add_notes_argument(lot_add)
    add_at_argument(lot_add)
    lots = commands.add_parser("lots", help="list QC lots by test and level")
    lots.add_argument("--test", default=None)
    lots.add_argument("--level", default=None, help="low, normal, or high")
    lots.add_argument("--on", default=None, help="as-of date for expiry, YYYY-MM-DD")
    add_page_arguments(lots)
    run = commands.add_parser("run", help="record a QC run; exit 1 on warning or rejection")
    run.add_argument("lot_id")
    run.add_argument("--value", required=True, help="measured value, exact decimal")
    add_notes_argument(run)
    add_at_argument(run)
    runs = commands.add_parser("runs", help="list a lot's QC runs with verdicts")
    runs.add_argument("lot_id")
    add_page_arguments(runs)
    status = commands.add_parser("status", help="QC status per test; exit 1 unless accepting")
    status.add_argument("--test", default=None, help="one panel test code (default: all)")
    status.add_argument("--on", default=None, help="as-of date for expiry, YYYY-MM-DD")
    chart = commands.add_parser("chart-summary", help="Levey-Jennings points and statistics")
    chart.add_argument("lot_id")
    chart.add_argument("--last", type=int, default=None,
                       help="summarise only the last N runs (rules keep full history)")


def _lot_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = moment_or_now(args.at, "at")
    lot = QcLot(lot_id=args.id, test_code=TestCode.parse(args.test),
                level=QcLevel.parse(args.level), lot_number=args.lot_number,
                target_mean=parse_qc_decimal(args.target_mean, "target_mean"),
                target_sd=parse_qc_decimal(args.target_sd, "target_sd"),
                unit=args.unit, expiry_date=parse_date(args.expiry, "expiry"),
                notes=args.notes)
    added = LabQcStore(store).add_lot(lot, actor=args.actor, at=at)
    log.info("qc.lot_added", lot_id=added.lot_id, actor=args.actor)
    emit(args, {"lot": _lot_payload(added, at.date())}, _lot_line(added, at.date()), out)
    return 0


def _lots(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = on_date(args)
    lots = LabQcStore(store).list_lots(
        test_code=TestCode.parse(args.test) if args.test else None,
        level=QcLevel.parse(args.level) if args.level else None,
        limit=args.limit, offset=args.offset)
    emit_listing(args, "lots", [_lot_payload(lot, on) for lot in lots],
                 [_lot_line(lot, on) for lot in lots], "no QC lots found", out=out)
    return 0


def _run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = LabQcStore(store).record_run(
        args.lot_id, parse_qc_decimal(args.value, "value"),
        actor=args.actor, at=at_moment(args), notes=args.notes)
    log.info("qc.run_recorded", lot_id=outcome.lot.lot_id, run_id=outcome.run.run_id,
             verdict=outcome.evaluation.verdict.value, actor=args.actor)
    payload: dict[str, object] = {"lot": _lot_payload(outcome.lot),
                                  "run": _run_payload(outcome.run),
                                  "evaluation": _evaluation_payload(outcome.evaluation)}
    point = QcChartPoint(outcome.run, outcome.evaluation.z, outcome.evaluation)
    emit(args, payload, _point_line(point), out)
    return 0 if outcome.evaluation.verdict is QcVerdict.ACCEPT else 1


def _runs(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    validate_page(args.limit, args.offset)
    points = LabQcStore(store).chart(args.lot_id).points
    shown = points[args.offset:args.offset + args.limit]
    emit_listing(args, "runs", [_point_payload(point) for point in shown],
                 [_point_line(point) for point in shown], "no QC runs recorded", out=out)
    return 0


def _level_payload(level: QcLevelStatus) -> dict[str, object]:
    return {"level": level.level.value, "state": level.state, "expired": level.expired,
            "lot": _lot_payload(level.lot) if level.lot else None,
            "latest_run": _run_payload(level.latest_run) if level.latest_run else None,
            "evaluation": _evaluation_payload(level.evaluation) if level.evaluation else None}


def _status_payload(status: QcTestStatus) -> dict[str, object]:
    return {"test_code": status.test_code.value, "overall": status.overall,
            "blocking": bool(status.blocking),
            "levels": [_level_payload(level) for level in status.levels]}


def _status_line(status: QcTestStatus) -> str:
    parts = []
    for level in status.levels:
        if level.lot is None:
            continue
        rules = ",".join(level.evaluation.rules) if level.evaluation else "-"
        expired = " expired" if level.expired else ""
        parts.append(f"{level.level.value} {level.lot.lot_id} {level.state}"
                     f" rules {rules or '-'}{expired}")
    detail = "; ".join(parts) or "no QC lots"
    return f"{status.test_code.value}\t{status.overall}\t{detail}"


def _status(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = on_date(args)
    qc = LabQcStore(store)
    codes = [TestCode.parse(args.test)] if args.test else list(TestCode)
    statuses = [qc.status_for_test(code, on=on) for code in codes]
    if args.test:
        payload = _status_payload(statuses[0])
    else:
        payload = {"on": on.isoformat(), "count": len(statuses),
                   "tests": [_status_payload(status) for status in statuses]}
    emit(args, payload, "\n".join(_status_line(status) for status in statuses), out)
    return 1 if any(status.overall in ("warning", "reject") for status in statuses) else 0


def _summary_payload(summary: LeveyJenningsSummary) -> dict[str, object]:
    return {"count": summary.count, "mean": _fraction_payload(summary.mean),
            "variance": _fraction_payload(summary.variance),
            "sd": _decimal_payload(summary.sd), "cv_percent": _decimal_payload(summary.cv_percent),
            "bias": _fraction_payload(summary.bias),
            "bias_percent": _fraction_payload(summary.bias_percent)}


def _chart(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    chart = LabQcStore(store).chart(args.lot_id, last=args.last)
    summary = chart.summary
    payload: dict[str, object] = {"lot": _lot_payload(chart.lot),
                                  "summary": _summary_payload(summary),
                                  "points": [_point_payload(point) for point in chart.points]}
    mean = _fraction_payload(summary.mean)
    bias = _fraction_payload(summary.bias)
    header = (f"{chart.lot.lot_id}\t{chart.lot.test_code.value}\t{chart.lot.level.value}"
              f"\tn {summary.count}\tmean {mean['decimal'] if mean else '-'}"
              f"\tsd {_decimal_payload(summary.sd) or '-'}"
              f"\tcv% {_decimal_payload(summary.cv_percent) or '-'}"
              f"\tbias {bias['decimal'] if bias else '-'} {chart.lot.unit}")
    lines = [header, *(_point_line(point) for point in chart.points)]
    emit(args, payload, "\n".join(lines), out)
    latest = chart.points[-1].evaluation.verdict if chart.points else QcVerdict.ACCEPT
    return 0 if latest is QcVerdict.ACCEPT else 1


_HANDLERS = {"lot-add": _lot_add, "lots": _lots, "run": _run, "runs": _runs,
             "status": _status, "chart-summary": _chart}

AREA = DbArea("qc", register, area_run(_HANDLERS, "qc_command"))
