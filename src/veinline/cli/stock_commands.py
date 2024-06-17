"""Stock commands: summary, FEFO, expiry sweep, targets, shortages."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.blood import BloodGroup, ComponentType
from veinline.cli.common import emit
from veinline.cli.inventory_context import NOW_HELP, Handler, Stores, emit_lines, now_moment
from veinline.cli.inventory_payloads import (
    assessment_lines,
    assessment_payload,
    stock_cell_payload,
    target_payload,
    unit_line,
    unit_payload,
)


def register_stock_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    stock = commands.add_parser("stock", help="stock summary grid by type and group")
    stock.add_argument("--now", default=None, help=NOW_HELP)
    fefo = commands.add_parser(
        "fefo", help="issuable units earliest-expiry first; exits 1 when none match"
    )
    fefo.add_argument("--component-type", required=True)
    fefo.add_argument("--recipient-group", default=None, help="for example A+")
    fefo.add_argument("--limit", type=int, default=20)
    fefo.add_argument("--now", default=None, help=NOW_HELP)
    expiring = commands.add_parser("expiring", help="units expiring within a window")
    expiring.add_argument("--hours", type=int, required=True)
    expiring.add_argument("--limit", type=int, default=100)
    expiring.add_argument("--now", default=None, help=NOW_HELP)
    sweep = commands.add_parser("sweep", help="expire units past their expiry instant")
    sweep.add_argument("--now", default=None, help=NOW_HELP)
    target = commands.add_parser("target-set", help="set a stock target for one cell")
    target.add_argument("--component-type", required=True)
    target.add_argument("--blood-group", required=True)
    target.add_argument("--target-units", type=int, required=True)
    commands.add_parser("targets", help="list stock targets")
    shortages = commands.add_parser(
        "shortages", help="compare stock to targets; exits 1 on any shortage"
    )
    shortages.add_argument("--now", default=None, help=NOW_HELP)


def stock_summary(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    cells = stores.stock.stock_summary(now=now_moment(args))
    nonzero = [c for c in cells if c.available or c.quarantined or c.expired_awaiting_sweep]
    lines = [
        f"{c.component_type.value}\t{c.blood_group.value}\tavailable {c.available}"
        f"\tquarantined {c.quarantined}\tawaiting sweep {c.expired_awaiting_sweep}"
        for c in nonzero
    ] or ["no stock held"]
    emit_lines(
        args,
        {
            "cells": [stock_cell_payload(cell) for cell in cells],
            "total_available": sum(cell.available for cell in cells),
            "total_quarantined": sum(cell.quarantined for cell in cells),
            "total_expired_awaiting_sweep": sum(cell.expired_awaiting_sweep for cell in cells),
        },
        lines,
        out,
    )
    return 0


def fefo(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    component = ComponentType.parse(args.component_type)
    recipient = BloodGroup.parse(args.recipient_group) if args.recipient_group else None
    units = stores.stock.fefo_list(
        component, recipient_group=recipient, now=now_moment(args), limit=args.limit
    )
    lines = [unit_line(unit) for unit in units] or [f"no issuable {component.value} units match"]
    emit_lines(
        args,
        {
            "component_type": component.value,
            "recipient_group": recipient.value if recipient else None,
            "units": [unit_payload(unit) for unit in units],
            "count": len(units),
        },
        lines,
        out,
    )
    return 0 if units else 1


def expiring(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    units = stores.stock.expiring_within(hours=args.hours, now=now_moment(args), limit=args.limit)
    lines = [unit_line(unit) for unit in units] or [f"nothing expires within {args.hours} hour(s)"]
    emit_lines(
        args,
        {"hours": args.hours, "count": len(units), "units": [unit_payload(unit) for unit in units]},
        lines,
        out,
    )
    return 0


def sweep(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    swept = stores.stock.expired_sweep(actor=args.actor, now=now_moment(args))
    lines = [f"expired {unit_id}" for unit_id in swept] or ["nothing to expire"]
    emit_lines(args, {"swept_unit_ids": list(swept), "count": len(swept)}, lines, out)
    return 0


def target_set(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    target = stores.targets.set_target(
        ComponentType.parse(args.component_type),
        BloodGroup.parse(args.blood_group),
        args.target_units,
        actor=args.actor,
    )
    text = (
        f"target {target.component_type.value} {target.blood_group.value} = {target.target_units}"
    )
    emit(args, {"target": target_payload(target)}, text, out)
    return 0


def targets(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    listed = stores.targets.list_targets()
    lines = [
        f"{t.component_type.value}\t{t.blood_group.value}\t{t.target_units}" for t in listed
    ] or ["no stock targets set"]
    emit_lines(
        args, {"targets": [target_payload(t) for t in listed], "count": len(listed)}, lines, out
    )
    return 0


def shortages(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    assessment = stores.targets.shortage_report(now=now_moment(args))
    emit_lines(args, assessment_payload(assessment), assessment_lines(assessment), out)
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
