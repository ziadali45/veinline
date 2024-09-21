"""Stock commands: summary, FEFO, expiry sweep, targets, shortages."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.blood import BloodGroup, ComponentType
from veinline.cli.common import SubParsers, emit, emit_record, emit_records, moment_or_now
from veinline.cli.inventory_context import NOW_HELP, Handler, Stores
from veinline.cli.inventory_payloads import assessment_lines, assessment_payload, unit_line
from veinline.records import render_values
from veinline.target_store import StockTarget


def _target_line(target: StockTarget) -> str:
    return f"{target.component_type.value}\t{target.blood_group.value}\t{target.target_units}"


def _add_now_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--now", default=None, help=NOW_HELP)


def register_stock_commands(commands: SubParsers) -> None:
    stock_grid = commands.add_parser("stock", help="stock summary grid by type and group")
    _add_now_argument(stock_grid)
    fefo_help = "issuable units earliest-expiry first; exits 1 when none match"
    fefo_parser = commands.add_parser("fefo", help=fefo_help)
    fefo_parser.add_argument("--component-type", required=True)
    fefo_parser.add_argument("--recipient-group", default=None, help="for example A+")
    fefo_parser.add_argument("--limit", type=int, default=20)
    _add_now_argument(fefo_parser)
    expiring_parser = commands.add_parser("expiring", help="units expiring within a window")
    expiring_parser.add_argument("--hours", type=int, required=True)
    expiring_parser.add_argument("--limit", type=int, default=100)
    _add_now_argument(expiring_parser)
    sweep_parser = commands.add_parser("sweep", help="expire units past their expiry instant")
    _add_now_argument(sweep_parser)
    target_parser = commands.add_parser("target-set", help="set a stock target for one cell")
    target_parser.add_argument("--component-type", required=True)
    target_parser.add_argument("--blood-group", required=True)
    target_parser.add_argument("--target-units", type=int, required=True)
    commands.add_parser("targets", help="list stock targets")
    shortages_help = "compare stock to targets; exits 1 on any shortage"
    shortages_parser = commands.add_parser("shortages", help=shortages_help)
    _add_now_argument(shortages_parser)


def stock_summary(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    cells = stores.stock.stock_summary(now=moment_or_now(args.now, "now"))
    nonzero = [c for c in cells if c.available or c.quarantined or c.expired_awaiting_sweep]
    cell_lines = [
        f"{c.component_type.value}\t{c.blood_group.value}\tavailable {c.available}"
        f"\tquarantined {c.quarantined}\tawaiting sweep {c.expired_awaiting_sweep}"
        for c in nonzero
    ]
    grid: dict[str, object] = {
        "cells": [render_values(cell) for cell in cells],
        "total_available": sum(cell.available for cell in cells),
        "total_quarantined": sum(cell.quarantined for cell in cells),
        "total_expired_awaiting_sweep": sum(cell.expired_awaiting_sweep for cell in cells),
    }
    emit(args, grid, "\n".join(cell_lines) or "no stock held", out)
    return 0


def fefo(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    component = ComponentType.parse(args.component_type)
    recipient = BloodGroup.parse(args.recipient_group) if args.recipient_group else None
    units = stores.stock.fefo_list(
        component, recipient_group=recipient, now=moment_or_now(args.now, "now"), limit=args.limit
    )
    fefo_lines = [unit_line(unit) for unit in units]
    fefo_payload: dict[str, object] = {
        "component_type": component.value,
        "recipient_group": recipient.value if recipient else None,
        "units": [render_values(unit) for unit in units],
        "count": len(units),
    }
    fefo_text = "\n".join(fefo_lines) or f"no issuable {component.value} units match"
    emit(args, fefo_payload, fefo_text, out)
    return 0 if units else 1


def expiring(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    units = stores.stock.expiring_within(
        hours=args.hours, now=moment_or_now(args.now, "now"), limit=args.limit
    )
    expiring_lines = [unit_line(unit) for unit in units]
    expiring_payload: dict[str, object] = {
        "hours": args.hours,
        "count": len(units),
        "units": [render_values(unit) for unit in units],
    }
    expiring_text = "\n".join(expiring_lines) or f"nothing expires within {args.hours} hour(s)"
    emit(args, expiring_payload, expiring_text, out)
    return 0


def sweep(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    swept = stores.stock.expired_sweep(actor=args.actor, now=moment_or_now(args.now, "now"))
    swept_lines = [f"expired {unit_id}" for unit_id in swept]
    swept_payload: dict[str, object] = {"swept_unit_ids": list(swept), "count": len(swept)}
    emit(args, swept_payload, "\n".join(swept_lines) or "nothing to expire", out)
    return 0


def target_set(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    target = stores.targets.set_target(
        ComponentType.parse(args.component_type),
        BloodGroup.parse(args.blood_group),
        args.target_units,
        actor=args.actor,
    )
    target_text = f"target {target.component_type.value} {target.blood_group.value}"
    emit_record(args, "target", target, f"{target_text} = {target.target_units}", out)
    return 0


def targets(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    listed = stores.targets.list_targets()
    emit_records(args, "targets", listed, _target_line, "no stock targets set", out=out)
    return 0


def shortages(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    assessment = stores.targets.shortage_report(now=moment_or_now(args.now, "now"))
    emit(args, assessment_payload(assessment), "\n".join(assessment_lines(assessment)), out)
    return 1 if assessment.has_shortage else 0


HANDLERS: dict[str, Handler] = {
    "stock": stock_summary,
    "fefo": fefo,
    "expiring": expiring,
    "sweep": sweep,
    "target-set": target_set,
    "targets": targets,
    "shortages": shortages,
}
