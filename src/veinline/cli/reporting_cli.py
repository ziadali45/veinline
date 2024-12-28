"""Operational reporting commands: read-only, exact numbers.

``cover`` and ``forecast`` exit 1 (payload still printed) when any
cell is below target or forecast demand over the horizon exceeds
the shelf; an unusable period or parameter exits 2 through the
shared typed errors. Rates and forecasts are exact fractions in
both text (``5/2``) and JSON (numerator/denominator), never floats.
No actor is required: nothing here mutates.
"""

from __future__ import annotations

import argparse
from datetime import date
from fractions import Fraction
from typing import TYPE_CHECKING, TextIO

from veinline.blood import BloodGroup, ComponentType
from veinline.cli.common import DbArea, SubParsers, emit, moment_or_now
from veinline.failures import reject
from veinline.forecasting import ForecastMethod
from veinline.records import render_values
from veinline.reporting_store import CoverRow, PeriodGranularity, ReportingStore
from veinline.timeutil import parse_date, parse_date_or_none, utc_now

if TYPE_CHECKING:
    from veinline.store import Store


def _fraction(value: Fraction | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {"fraction": str(value), "numerator": value.numerator, "denominator": value.denominator}


def _fraction_text(value: Fraction | None, *, none: str = "n/a") -> str:
    return none if value is None else str(value)


def _period_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from", dest="date_from", required=True, help="first date, YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", required=True, help="last date, YYYY-MM-DD")


def _forecast_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--now", default=None, help="ISO datetime; naive values are read as UTC")
    parser.add_argument("--history-days", type=int, default=28,
                        help="complete past days of issued demand (default 28)")
    parser.add_argument("--horizon-days", type=int, default=7, help="forecast horizon (default 7)")
    parser.add_argument("--method", default="moving_average",
                        help="moving_average or exponential")
    parser.add_argument("--window", type=int, default=7, help="moving-average window days")
    parser.add_argument("--alpha", default="3/10",
                        help="exponential smoothing weight, exact fraction e.g. 3/10")
    parser.add_argument("--lead-days", type=int, default=2, help="collection lead time days")
    parser.add_argument("--cover-days", type=int, default=5, help="desired cover days")


def register(sub: SubParsers) -> None:
    commands = sub.add_parser(
        "report", help="operational reports and demand forecasting (read-only)"
    ).add_subparsers(dest="report_command", required=True)
    collections = commands.add_parser("collections", help="collections by period/site/type")
    _period_arguments(collections)
    collections.add_argument("--by", default="day", help="period granularity: day, week, month")
    for name, help_text in (("issues", "issues by hospital/component/group"),
                            ("wastage", "expiry and discard wastage by cell"),
                            ("turnaround", "donation-to-release turnaround")):
        _period_arguments(commands.add_parser(name, help=help_text))
    cover = commands.add_parser("cover", help="stock cover vs target and forecast; exit 1 flagged")
    _forecast_arguments(cover)
    forecast = commands.add_parser("forecast", help="demand forecast and reorder suggestion")
    _forecast_arguments(forecast)
    forecast.add_argument("--component-type", default=None, help="with --blood-group, one cell")
    forecast.add_argument("--blood-group", default=None, help="with --component-type, one cell")
    retention = commands.add_parser("retention", help="repeat-donor rate and lapsed donors")
    retention.add_argument("--as-of", default=None, help="date, YYYY-MM-DD (default today UTC)")
    retention.add_argument("--lapsed-days", type=int, default=365)
    retention.add_argument("--limit", type=int, default=100)


def _dates(args: argparse.Namespace) -> tuple[date, date]:
    return parse_date(args.date_from, "from"), parse_date(args.date_to, "to")


def _collections(args: argparse.Namespace, reports: ReportingStore, out: TextIO) -> int:
    date_from, date_to = _dates(args)
    granularity = PeriodGranularity.parse(args.by)
    rows = reports.collections(date_from, date_to, granularity=granularity)
    balance = reports.collection_balance(date_from, date_to)
    payload = {
        "from": args.date_from, "to": args.date_to, "by": granularity.value,
        "collections": [render_values(row) for row in rows],
        "total_donations": sum(row.donations for row in rows),
        "total_volume_ml": sum(row.volume_ml for row in rows),
        "balance": [{**render_values(row), "net": row.balance.net,
                     "collected_per_issued": _fraction(row.balance.ratio)} for row in balance],
    }
    lines = [f"{r.period}\t{r.site}\t{r.donation_type.value}\tdonations {r.donations}"
             f"\tdonors {r.donors}\tvolume_ml {r.volume_ml}" for r in rows]
    lines += [f"balance\t{r.blood_group.value}\tcollected {r.collected_donations}"
              f"\tissued {r.issued_units}\tnet {r.balance.net}"
              f"\tcollected_per_issued {_fraction_text(r.balance.ratio)}" for r in balance]
    emit(args, payload, "\n".join(lines) or "no collections in period", out)
    return 0


def _issues(args: argparse.Namespace, reports: ReportingStore, out: TextIO) -> int:
    date_from, date_to = _dates(args)
    rows = reports.issues(date_from, date_to)
    payload = {"from": args.date_from, "to": args.date_to,
                                  "issues": [render_values(row) for row in rows],
                                  "total_units": sum(row.units for row in rows)}
    lines = [f"{r.hospital_id}\t{r.hospital_name}\t{r.component_type.value}\t{r.blood_group.value}"
             f"\tissue_notes {r.issue_notes}\tunits {r.units}" for r in rows]
    emit(args, payload, "\n".join(lines) or "no issues in period", out)
    return 0


def _wastage(args: argparse.Namespace, reports: ReportingStore, out: TextIO) -> int:
    date_from, date_to = _dates(args)
    rows = reports.wastage(date_from, date_to)
    payload = {
        "from": args.date_from, "to": args.date_to,
        "wastage": [{**render_values(row), "wastage_rate": _fraction(row.rate)} for row in rows],
        "total_issued": sum(row.issued for row in rows),
        "total_expired": sum(row.expired for row in rows),
        "total_discarded": sum(row.discarded for row in rows),
    }
    lines = [f"{r.component_type.value}\t{r.blood_group.value}\tissued {r.issued}"
             f"\texpired {r.expired}\tdiscarded {r.discarded}"
             f"\twastage_rate {_fraction_text(r.rate)}" for r in rows]
    emit(args, payload, "\n".join(lines) or "no resolved units in period", out)
    return 0


def _alpha(text: str) -> Fraction:
    try:
        return Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        return reject(f"alpha {text!r} is not an exact fraction such as 3/10", "bad_alpha")


def _cover_rows(args: argparse.Namespace, reports: ReportingStore) -> tuple[CoverRow, ...]:
    return reports.cover_report(
        now=moment_or_now(args.now, "now"), history_days=args.history_days,
        horizon_days=args.horizon_days, method=ForecastMethod.parse(args.method),
        window=args.window, alpha=_alpha(args.alpha), lead_days=args.lead_days,
        cover_days=args.cover_days)


def _cover_payload(args: argparse.Namespace, rows: tuple[CoverRow, ...]) -> dict[str, object]:
    return {
        "method": ForecastMethod.parse(args.method).value, "history_days": args.history_days,
        "horizon_days": args.horizon_days, "window": args.window,
        "alpha": _fraction(_alpha(args.alpha)),
        "lead_days": args.lead_days, "cover_days": args.cover_days,
        "flagged_cells": sum(row.flagged for row in rows),
        "cells": [{**{key: value for key, value in render_values(row).items()
                      if key not in ("forecast_daily", "cover")},
                   "forecast_daily": _fraction(row.forecast_daily),
                   "cover_days_exact": _fraction(row.cover), "below_target": row.below_target,
                   "forecast_shortage": row.forecast_shortage} for row in rows],
    }


def _cover_line(row: CoverRow) -> str:
    flags = ",".join(name for name, on in (("below_target", row.below_target),
                                           ("forecast_shortage", row.forecast_shortage)) if on)
    return (f"{row.component_type.value}\t{row.blood_group.value}\tavailable {row.available}"
            f"\ttarget {row.target}\thistory_units {row.history_units}"
            f"\tforecast_daily {row.forecast_daily}\thorizon_demand {row.horizon_demand_units}"
            f"\tcover_days {_fraction_text(row.cover, none='unbounded')}"
            f"\treorder {row.reorder_units}" + (f"\t{flags}" if flags else ""))


def _emit_cover(args: argparse.Namespace, rows: tuple[CoverRow, ...],
                payload: dict[str, object], lines: list[str], out: TextIO) -> int:
    emit(args, payload, "\n".join(lines) or "no managed stock cells", out)
    return 1 if any(row.flagged for row in rows) else 0


def _cover(args: argparse.Namespace, reports: ReportingStore, out: TextIO) -> int:
    rows = _cover_rows(args, reports)
    return _emit_cover(args, rows, _cover_payload(args, rows),
                       [_cover_line(row) for row in rows], out)


def _forecast(args: argparse.Namespace, reports: ReportingStore, out: TextIO) -> int:
    rows = _cover_rows(args, reports)
    payload = _cover_payload(args, rows)
    lines = [_cover_line(row) for row in rows]
    if bool(args.component_type) != bool(args.blood_group):
        reject("give both --component-type and --blood-group", "incomplete_cell")
    if args.component_type:
        component = ComponentType.parse(args.component_type)
        group = BloodGroup.parse(args.blood_group)
        rows = tuple(row for row in rows
                     if row.component_type is component and row.blood_group is group)
        demand = reports.demand_series(component, group, now=moment_or_now(args.now, "now"),
                                       history_days=args.history_days)
        payload = {**_cover_payload(args, rows),
                   "demand_series": [{"day": p.day.isoformat(), "units": p.units}
                                     for p in demand.points]}
        lines = [_cover_line(row) for row in rows]
        lines += [f"{p.day.isoformat()}\tissued {p.units}" for p in demand.points]
    return _emit_cover(args, rows, payload, lines, out)


def _retention(args: argparse.Namespace, reports: ReportingStore, out: TextIO) -> int:
    as_of = parse_date_or_none(args.as_of, "as-of") or utc_now().date()
    report = reports.retention(as_of=as_of, lapsed_days=args.lapsed_days, limit=args.limit)
    payload = {
        "as_of": as_of.isoformat(), "lapsed_days": report.lapsed_days,
        "total_donors": report.total_donors, "repeat_donors": report.repeat_donors,
        "repeat_rate": _fraction(report.repeat_rate), "lapsed_count": report.lapsed_count,
        "lapsed": [render_values(donor) for donor in report.lapsed],
    }
    lines = [f"donors {report.total_donors}\trepeat {report.repeat_donors}"
             f"\trepeat_rate {_fraction_text(report.repeat_rate)}\tlapsed {report.lapsed_count}"]
    lines += [f"lapsed\t{d.donor_id}\tlast {d.last_donation_on.isoformat()}"
              f"\tdonations {d.donations}" for d in report.lapsed]
    emit(args, payload, "\n".join(lines), out)
    return 0


def _turnaround(args: argparse.Namespace, reports: ReportingStore, out: TextIO) -> int:
    date_from, date_to = _dates(args)
    report = reports.turnaround(date_from, date_to)
    median_hours = None if report.median_seconds is None else report.median_seconds / 3600
    payload = {
        "from": args.date_from, "to": args.date_to, "releases": report.releases,
        "median_seconds": _fraction(report.median_seconds), "median_hours": _fraction(median_hours),
        "mean_seconds": _fraction(report.mean_seconds),
        "fastest_seconds": report.fastest_seconds, "slowest_seconds": report.slowest_seconds,
    }
    text = (f"releases {report.releases}\tmedian_hours {_fraction_text(median_hours)}"
            f"\tmedian_seconds {_fraction_text(report.median_seconds)}"
            f"\tmean_seconds {_fraction_text(report.mean_seconds)}"
            f"\tfastest_seconds {report.fastest_seconds}\tslowest_seconds {report.slowest_seconds}")
    emit(args, payload, text, out)
    return 0


_HANDLERS = {"collections": _collections, "issues": _issues, "wastage": _wastage,
             "cover": _cover, "forecast": _forecast, "retention": _retention,
             "turnaround": _turnaround}


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _HANDLERS[args.report_command](args, ReportingStore(store), out)


AREA = DbArea("report", register, run)
