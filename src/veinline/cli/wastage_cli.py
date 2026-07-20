"""Wastage commands: record, summary, pareto, expiry-risk.

``record`` is the managed path for losing a unit: it writes the
root-caused event and moves a live unit out of stock atomically.
``summary`` reports exact resolved rates by component (judged
against target bands), group, site, and month, exiting 1 with the
full payload when any component breaches its ceiling. ``pareto``
ranks root causes by exact share. ``expiry-risk`` forecasts shelf
stock expiring inside the horizon against issued-demand history,
exiting 1 when any cell is flagged. Unusable input exits 2.
"""

from __future__ import annotations

import argparse
from datetime import date
from typing import TextIO

from veinline import wastage
from veinline.billing import format_money
from veinline.blood import BloodGroup, ComponentType
from veinline.cli import common as cli
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date
from veinline.wastage_store import WastagePareto, WastageStore, WastageSummary

_fraction = cli.decimal_fraction_payload


def _cell_payload(cell: wastage.RateCell) -> dict[str, object]:
    return render_values(cell, rate=cli.decimal_fraction_payload(cell.rate),
                         resolved=cell.resolved,
                         mean_cost_minor=cli.decimal_fraction_payload(cell.mean_cost_minor),
                         cost=format_money(cell.cost_minor))


def _cell_line(cell: wastage.RateCell) -> str:
    rate = str(cell.rate) if cell.rate is not None else "n/a"
    return (f"{cell.dimension}\t{cell.key}\twasted {cell.wasted}\tissued {cell.issued}"
            f"\trate {rate}\tcost {format_money(cell.cost_minor)}")


def _period_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from", dest="date_from", required=True,
                        help="first date, YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", required=True,
                        help="last date, YYYY-MM-DD")
    cli.add_component_type_argument(parser)
    parser.add_argument("--blood-group", default=None)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "wastage", "blood wastage recording and analytics")
    record = commands.add_parser("record", help="record one unit's loss with its reason")
    record.add_argument("unit_id")
    record.add_argument("--id", required=True, help="unique wastage event identifier")
    record.add_argument("--reason", required=True,
                        help="expired, outdated_stock, temperature_excursion, "
                             "transport_failure, broken, clinical_discard, "
                             "reactive_test, quality_failure, labelling_error, other")
    record.add_argument("--location", default=None,
                        help="site wasted at; defaults to the unit's shelf location")
    record.add_argument("--unit-cost-minor", type=int, default=None,
                        help="replacement cost in minor units; defaults by component")
    cli.add_mutation_arguments(record)
    for name, help_text in (("summary", "rates by component/group/site/month; exit 1 on breach"),
                            ("pareto", "root-cause Pareto, exact shares")):
        _period_arguments(commands.add_parser(name, help=help_text))
    risk = commands.add_parser(
        "expiry-risk", help="expiring stock vs forecast demand; exit 1 if flagged")
    cli.add_at_argument(risk)
    risk.add_argument("--horizon-days", type=int, default=7)
    risk.add_argument("--history-days", type=int, default=28,
                      help="complete past days of issued demand (default 28)")
    cli.add_component_type_argument(risk)
    risk.add_argument("--blood-group", default=None)


def _filters(args: argparse.Namespace) -> tuple[ComponentType | None, BloodGroup | None]:
    return (cli.parse_or_none(ComponentType, args.component_type),
            cli.parse_or_none(BloodGroup, args.blood_group))


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    event = WastageStore(store).record(
        args.id, args.unit_id, wastage.WastageReason.parse(args.reason),
        wasted_at=cli.at_moment(args), location_id=args.location,
        unit_cost_minor=args.unit_cost_minor, notes=args.notes, actor=args.actor)
    payload = render_values(event, category=event.category.value,
                            avoidable=event.avoidable,
                            cost=format_money(event.unit_cost_minor))
    text = (f"{event.event_id}\t{event.unit_id}\t{event.component_type.value}"
            f"\t{event.blood_group.value}\t{event.reason.value}"
            f"\t{event.location_id or '(unplaced)'}"
            f"\tcost {format_money(event.unit_cost_minor)}")
    return cli.emit(args, {"wastage_event": payload}, text, out)


def _period_payload(date_from: date, date_to: date,
                    total_cost_minor: int) -> dict[str, object]:
    return {"from": date_from.isoformat(), "to": date_to.isoformat(),
            "total_cost_minor": total_cost_minor,
            "total_cost": format_money(total_cost_minor)}


def _summary_payload(summary: WastageSummary) -> dict[str, object]:
    return {
        **_period_payload(summary.date_from, summary.date_to, summary.total_cost_minor),
        "overall": _cell_payload(summary.overall),
        "by_component": [
            {**_cell_payload(row.cell), "band": row.assessment.band.value,
             "warning_rate": cli.decimal_fraction_payload(row.assessment.warning_rate),
             "max_rate": cli.decimal_fraction_payload(row.assessment.max_rate),
             "excess": cli.decimal_fraction_payload(row.assessment.excess)}
            for row in summary.by_component],
        "by_group": [_cell_payload(cell) for cell in summary.by_group],
        "by_site": [_cell_payload(cell) for cell in summary.by_site],
        "by_period": [_cell_payload(cell) for cell in summary.by_period],
        "avoidable_share": cli.decimal_fraction_payload(summary.avoidable_share),
        "breaches": [row.cell.key for row in summary.breaches],
        "warnings": [row.cell.key for row in summary.warnings],
    }


def _scoped(args: argparse.Namespace) -> tuple[date, date, ComponentType | None,
                                                BloodGroup | None]:
    component_type, blood_group = _filters(args)
    return (parse_date(args.date_from, "from"), parse_date(args.date_to, "to"),
            component_type, blood_group)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    date_from, date_to, component_type, blood_group = _scoped(args)
    summary = WastageStore(store).summary(
        date_from, date_to, component_type=component_type, blood_group=blood_group)
    lines = [_cell_line(summary.overall)]
    lines += [f"{_cell_line(row.cell)}\tband {row.assessment.band.value}"
              f"\tmax {row.assessment.max_rate}" for row in summary.by_component]
    lines += [_cell_line(cell) for cell in
              (*summary.by_group, *summary.by_site, *summary.by_period)]
    avoidable = (str(summary.avoidable_share)
                 if summary.avoidable_share is not None else "n/a")
    lines.append(f"avoidable_share {avoidable}"
                 f"\ttotal_cost {format_money(summary.total_cost_minor)}")
    cli.emit(args, _summary_payload(summary), "\n".join(lines), out)
    return 1 if summary.breaches else 0


def _pareto_payload(result: WastagePareto) -> dict[str, object]:
    vital = {row.reason for row in result.vital}
    return {
        **_period_payload(result.date_from, result.date_to, result.total_cost_minor),
        "pareto": [render_values(row, share=cli.decimal_fraction_payload(row.share),
                                 cumulative_share=cli.decimal_fraction_payload(row.cumulative_share),
                                 cost_share=cli.decimal_fraction_payload(row.cost_share),
                                 category=row.reason.category.value, avoidable=row.reason.avoidable,
                                 vital_few=row.reason in vital, cost=format_money(row.cost_minor))
                   for row in result.rows],
        "vital_few": [row.reason.value for row in result.vital],
        "total_units": result.total_units,
        "avoidable_share": cli.decimal_fraction_payload(result.avoidable_share),
    }


def _pareto(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    date_from, date_to, component_type, blood_group = _scoped(args)
    result = WastageStore(store).pareto(
        date_from, date_to, component_type=component_type, blood_group=blood_group)
    vital = {row.reason for row in result.vital}
    lines = [f"{row.reason.value}\t{row.reason.category.value}\tunits {row.units}"
             f"\tshare {row.share}\tcumulative {row.cumulative_share}"
             f"\tcost {format_money(row.cost_minor)}"
             f"{' vital' if row.reason in vital else ''}" for row in result.rows]
    return cli.emit(args, _pareto_payload(result),
             "\n".join(lines) or "no wastage in period", out)


def _expiry_risk(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    component_type, blood_group = _filters(args)
    at = cli.at_moment(args)
    cells = WastageStore(store).expiry_risk(
        at=at, horizon_days=args.horizon_days, history_days=args.history_days,
        component_type=component_type, blood_group=blood_group)
    payload: dict[str, object] = {
        "at": at.isoformat(), "horizon_days": args.horizon_days,
        "history_days": args.history_days,
        "cells": [render_values(
            cell, daily_demand=cli.decimal_fraction_payload(cell.daily_demand),
            expected_demand=cli.decimal_fraction_payload(cell.expected_demand),
            expected_waste=cli.decimal_fraction_payload(cell.expected_waste),
            waste_share=cli.decimal_fraction_payload(cell.waste_share), band=cell.band.value,
            flagged=cell.flagged) for cell in cells],
        "flagged": [f"{cell.component_type.value}/{cell.blood_group.value}"
                    for cell in cells if cell.flagged],
    }
    lines = [f"{cell.component_type.value}\t{cell.blood_group.value}"
             f"\texpiring {cell.expiring_units}\talready_expired {cell.already_expired}"
             f"\tdaily_demand {cell.daily_demand}\texpected_waste {cell.expected_waste}"
             f"\tat_risk {cell.at_risk_units}\tband {cell.band.value}"
             for cell in cells]
    return cli.emit_verdict(args, payload, "\n".join(lines) or "nothing expiring in horizon", out,
                            ok=not (any(cell.flagged for cell in cells)))


AREA = cli.DbArea("wastage", register, cli.area_run(
    {"record": _record, "summary": _summary, "pareto": _pareto,
     "expiry-risk": _expiry_risk}, "wastage_command"))
