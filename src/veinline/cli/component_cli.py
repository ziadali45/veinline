"""Component preparation commands: derive, pool, split, process, trace."""

from __future__ import annotations

import argparse
from datetime import datetime
from typing import TextIO

from veinline.blood import BloodGroup, ComponentType
from veinline.cli.common import DATETIME_HELP, DbArea, add_page_arguments, emit, log
from veinline.component_lifecycle import ComponentLifecycle
from veinline.component_records import list_units, trace_unit, yield_summary
from veinline.component_store import ComponentStore
from veinline.components import (
    ComponentStatus,
    ComponentUnit,
    DiscardReason,
    ProcessingAction,
    Units,
)
from veinline.failures import reject
from veinline.preparation import ComponentYield, Yields
from veinline.repository import render_values
from veinline.store import Store
from veinline.timeutil import parse_datetime, utc_now


def unit_payload(unit: ComponentUnit) -> dict[str, object]:
    return render_values(unit)


def _unit_line(unit: ComponentUnit) -> str:
    return (
        f"{unit.unit_id}\t{unit.component_type.value}\t{unit.blood_group.value}"
        f"\t{unit.status.value}\t{unit.volume_ml}ml"
        f"\texpires {unit.expires_at.isoformat()}"
    )


def _parse_yields(raw: list[str]) -> Yields:
    yields: list[ComponentYield] = []
    for entry in raw:
        kind, separator, volume = entry.partition(":")
        if not separator or not volume.strip().isdigit():
            reject(f"yield {entry!r} must look like red_cells:280", "bad_yield")
        yields.append(ComponentYield(ComponentType.parse(kind), int(volume)))
    return tuple(yields)


def _parse_volumes(raw: str) -> tuple[int, ...]:
    parts = [part.strip() for part in raw.split(",")]
    if not parts or any(not part.isdigit() for part in parts):
        reject(f"volumes {raw!r} must look like 135,140", "bad_volumes")
    return tuple(int(part) for part in parts)


def _at(args: argparse.Namespace) -> datetime:
    return parse_datetime(args.at, "at") if args.at else utc_now()


def _command(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    name: str,
    help_text: str,
    *,
    unit: bool = False,
    at: bool = False,
) -> argparse.ArgumentParser:
    parser = commands.add_parser(name, help=help_text)
    if unit:
        parser.add_argument("unit_id")
    if at:
        parser.add_argument("--at", default=None, help=DATETIME_HELP)
    return parser


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    component = sub.add_parser("component", help="component preparation and traceability")
    component.set_defaults(at=None)
    commands = component.add_subparsers(dest="component_command", required=True)
    derive = _command(commands, "derive", "derive components from a donation", at=True)
    derive.add_argument("donation_id")
    derive.add_argument(
        "--yield",
        dest="yields",
        action="append",
        required=True,
        help="component_type:volume_ml, repeatable, e.g. red_cells:280",
    )
    pool = _command(commands, "pool", "pool 4-6 buffy-coat platelet units", at=True)
    pool.add_argument("unit_ids", nargs="+")
    split = _command(commands, "split", "split a unit into aliquots", unit=True, at=True)
    split.add_argument("--volumes", required=True, help="comma-separated ml, e.g. 135,140")
    cryo = _command(commands, "cryo", "make cryoprecipitate from frozen plasma", unit=True, at=True)
    cryo.add_argument("--volume", type=int, default=15, help="cryoprecipitate volume in ml")
    process = _command(
        commands, "process", "irradiate, wash, freeze, or thaw a unit", unit=True, at=True
    )
    process.add_argument("--action", required=True, help="irradiate, wash, freeze, or thaw")
    discard = _command(commands, "discard", "discard a unit with a recorded reason", unit=True)
    discard.add_argument("--reason", required=True, help="for example clotted or reactive_test")
    discard.add_argument("--notes", default="")
    _command(commands, "release", "release a unit whose donation is released", unit=True, at=True)
    _command(commands, "expire", "mark a unit expired at/after its expiry", unit=True, at=True)
    _command(commands, "show", "show one component unit", unit=True)
    listing = _command(commands, "list", "list component units")
    for flag, dest in (
        ("--type", "component_type"),
        ("--group", "group"),
        ("--status", "status"),
        ("--donation", "donation"),
    ):
        listing.add_argument(flag, dest=dest, default=None)
    listing.add_argument("--expiring-before", default=None, help=DATETIME_HELP)
    add_page_arguments(listing)
    _command(commands, "trace", "trace a unit's lineage and source donations", unit=True)
    _command(commands, "summary", "component counts, volumes, and discard reasons")


def _emit_units(args: argparse.Namespace, units: Units, verb: str, out: TextIO) -> int:
    lines = [_unit_line(unit) for unit in units] or [f"no units {verb}"]
    emit(
        args,
        {"units": [unit_payload(unit) for unit in units], "count": len(units)},
        text="\n".join(lines),
        out=out,
    )
    return 0


def _emit_unit(args: argparse.Namespace, unit: ComponentUnit, text: str, out: TextIO) -> int:
    emit(args, {"unit": unit_payload(unit)}, text=text, out=out)
    return 0


def _run_preparation(
    command: str, args: argparse.Namespace, store: Store, out: TextIO
) -> int | None:
    preparation = ComponentStore(store)
    if command == "derive":
        units = preparation.derive_components(
            args.donation_id, _parse_yields(args.yields), actor=args.actor, at=_at(args)
        )
        log.info("component.derived", donation_id=args.donation_id, units=len(units))
        return _emit_units(args, units, "derived", out)
    if command == "pool":
        pool = preparation.pool_platelets(tuple(args.unit_ids), actor=args.actor, at=_at(args))
        return _emit_unit(args, pool, f"pooled into {_unit_line(pool)}", out)
    if command == "split":
        children = preparation.split_unit(
            args.unit_id, _parse_volumes(args.volumes), actor=args.actor, at=_at(args)
        )
        return _emit_units(args, children, "split", out)
    if command == "cryo":
        child = preparation.make_cryoprecipitate(
            args.unit_id, actor=args.actor, at=_at(args), volume_ml=args.volume
        )
        return _emit_unit(args, child, f"made {_unit_line(child)}", out)
    return None


def _run_lifecycle(command: str, args: argparse.Namespace, store: Store, out: TextIO) -> int | None:
    lifecycle = ComponentLifecycle(store)
    if command == "process":
        unit = lifecycle.process_unit(
            args.unit_id, ProcessingAction.parse(args.action), actor=args.actor, at=_at(args)
        )
        return _emit_unit(args, unit, f"{args.action} applied: {_unit_line(unit)}", out)
    if command == "discard":
        unit = lifecycle.discard_unit(
            args.unit_id, DiscardReason.parse(args.reason), actor=args.actor, notes=args.notes
        )
        return _emit_unit(args, unit, f"discarded {_unit_line(unit)}", out)
    if command in ("release", "expire"):
        move = lifecycle.release_unit if command == "release" else lifecycle.expire_unit
        unit = move(args.unit_id, actor=args.actor, at=_at(args))
        return _emit_unit(args, unit, f"{command}d {_unit_line(unit)}", out)
    return None


def _run_queries(command: str, args: argparse.Namespace, store: Store, out: TextIO) -> int:
    if command == "show":
        unit = ComponentStore(store).get_unit(args.unit_id)
        return _emit_unit(args, unit, _unit_line(unit), out)
    if command == "list":
        units = list_units(
            store,
            component_type=ComponentType.parse(args.component_type)
            if args.component_type
            else None,
            blood_group=BloodGroup.parse(args.group) if args.group else None,
            status=ComponentStatus.parse(args.status) if args.status else None,
            donation_id=args.donation,
            expiring_before=parse_datetime(args.expiring_before, "expiring-before")
            if args.expiring_before
            else None,
            limit=args.limit,
            offset=args.offset,
        )
        return _emit_units(args, units, "found", out)
    if command == "trace":
        trace = trace_unit(store, args.unit_id)
        payload: dict[str, object] = {
            "unit": unit_payload(trace.unit),
            "ancestors": [unit_payload(unit) for unit in trace.ancestors],
            "descendants": [unit_payload(unit) for unit in trace.descendants],
            "source_donation_ids": list(trace.source_donation_ids),
        }
        lines = [_unit_line(trace.unit)]
        for label, group in (("ancestors", trace.ancestors), ("descendants", trace.descendants)):
            lines.append(f"{label}: " + (", ".join(u.unit_id for u in group) or "none"))
        lines.append("source donations: " + (", ".join(trace.source_donation_ids) or "none"))
        emit(args, payload, text="\n".join(lines), out=out)
        return 0
    summary = yield_summary(store)
    rows = [
        {
            "component_type": row.component_type.value,
            "status": row.status.value,
            "unit_count": row.unit_count,
            "volume_ml": row.volume_ml,
        }
        for row in summary.by_type_and_status
    ]
    payload = {
        "by_type_and_status": rows,
        "discards_by_reason": [
            {"reason": reason.value, "unit_count": count}
            for reason, count in summary.discards_by_reason
        ],
        "total_units": summary.total_units,
        "total_volume_ml": summary.total_volume_ml,
    }
    lines = [
        f"{r['component_type']}\t{r['status']}\t{r['unit_count']}\t{r['volume_ml']}ml" for r in rows
    ]
    lines += [f"discarded {reason.value}\t{count}" for reason, count in summary.discards_by_reason]
    lines.append(f"total\t{summary.total_units}\t{summary.total_volume_ml}ml")
    emit(args, payload, text="\n".join(lines), out=out)
    return 0


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = _run_preparation(args.component_command, args, store, out)
    if result is None:
        result = _run_lifecycle(args.component_command, args, store, out)
    if result is None:
        result = _run_queries(args.component_command, args, store, out)
    return result


AREA = DbArea("component", register, run)
