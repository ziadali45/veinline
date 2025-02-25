"""Inter-site transfer commands: suggest, request, move, reconcile.

``suggest`` is a read that answers with exact proposed moves and
exits 1 with its payload when no site pair can rebalance, so a
scheduled check can alert on the exit code. ``receive`` likewise
prints the full reconciliation and exits 1 when the receipt was
short (any damaged or missing unit); conflicts exit 1 and unusable
input exits 2 through the typed error payload, as everywhere else.
"""

from __future__ import annotations

import argparse
from datetime import timedelta
from typing import TextIO

from veinline.blood import BloodGroup, ComponentType
from veinline.cli import common as cli
from veinline.orders import Urgency
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_datetime
from veinline.transfer_store import TransferStore
from veinline.transfers import (
    DEFAULT_MIN_SHELF_HOURS,
    SiteStockTarget,
    TransferRequest,
    TransferStatus,
    TransferSuggestion,
    TransferUnit,
)
from veinline.validation import require_int_range


def _transfer_line(request: TransferRequest) -> str:
    return (f"{request.transfer_id}\t{request.status.value}\t{request.quantity} "
            f"{request.component_type.value} {request.blood_group.value}\t"
            f"{request.from_location_id} -> {request.to_location_id}\t{request.urgency.value}")


def _cell_filter(
    args: argparse.Namespace
) -> tuple[ComponentType | None, BloodGroup | None]:
    component = ComponentType.parse(args.component_type) if args.component_type else None
    group = BloodGroup.parse(args.blood_group) if args.blood_group else None
    return component, group


def _suggestion_line(move: TransferSuggestion) -> str:
    return (f"{move.from_location_id} -> {move.to_location_id}\t{move.quantity} "
            f"{move.component_type.value} {move.blood_group.value}\t"
            f"source {move.from_available}/{move.from_target} "
            f"destination {move.to_available}/{move.to_target}")


def _target_line(target: SiteStockTarget) -> str:
    return (f"{target.location_id}\t{target.component_type.value} {target.blood_group.value}"
            f"\ttarget {target.target_units}")


def _unit_line(unit: TransferUnit) -> str:
    return f"{unit.unit_id}\t{unit.outcome.value}"


def _emit_transfer(args: argparse.Namespace, request: TransferRequest, out: TextIO) -> int:
    cli.emit_record(args, "transfer", request, _transfer_line(request), out)
    return 0


def _add_cell_arguments(parser: argparse.ArgumentParser, *, required: bool) -> None:
    parser.add_argument("--component-type", required=required, default=None,
                        help="whole_blood, red_cells, plasma, platelets, cryoprecipitate")
    parser.add_argument("--blood-group", required=required, default=None, help="e.g. O-")


def _transfer_command(
    commands: cli.SubParsers, name: str, help_text: str, *, at: bool = True
) -> argparse.ArgumentParser:
    parser = commands.add_parser(name, help=help_text)
    parser.add_argument("transfer_id")
    if at:
        cli.add_at_argument(parser)
    return parser


def _register_planning(commands: cli.SubParsers) -> None:
    suggest = commands.add_parser("suggest", help="propose exact moves between sites")
    _add_cell_arguments(suggest, required=False)
    cli.add_at_argument(suggest)
    target = commands.add_parser("target", help="set one site's stock target for a cell")
    target.add_argument("--location", required=True, help="site location identifier")
    _add_cell_arguments(target, required=True)
    target.add_argument("--target-units", type=int, required=True)
    targets = commands.add_parser("targets", help="list site stock targets")
    targets.add_argument("--location", default=None)
    cli.add_page_arguments(targets)
    request = commands.add_parser("request", help="request a transfer between two sites")
    request.add_argument("--id", required=True, help="unique transfer identifier")
    request.add_argument("--from", dest="from_location", required=True, help="source site")
    request.add_argument("--to", dest="to_location", required=True, help="destination site")
    _add_cell_arguments(request, required=True)
    request.add_argument("--quantity", type=int, required=True)
    request.add_argument("--urgency", default="routine", help="routine, urgent, or emergency")
    cli.add_notes_argument(request)
    cli.add_at_argument(request)
    transfers_list = commands.add_parser("list", help="list transfer requests")
    transfers_list.add_argument("--status", default=None)
    transfers_list.add_argument("--from", dest="from_location", default=None)
    transfers_list.add_argument("--to", dest="to_location", default=None)
    cli.add_page_arguments(transfers_list)
    _transfer_command(commands, "show", "show one transfer and its units", at=False)
def _register_movement(commands: cli.SubParsers) -> None:
    _transfer_command(commands, "approve", "approve a requested transfer")
    pick = _transfer_command(commands, "pick", "pick FEFO units at the source site")
    pick.add_argument("--arrives-at", default=None, help="expected arrival, ISO datetime")
    pick.add_argument("--transit-hours", type=int, default=24,
                      help="expected transit when --arrives-at is not given")
    pick.add_argument("--min-shelf-hours", type=int, default=DEFAULT_MIN_SHELF_HOURS,
                      help="shelf life that must remain on arrival")
    dispatch = _transfer_command(commands, "dispatch", "dispatch picked units in a transport box")
    dispatch.add_argument("--box", required=True, help="transport box location identifier")
    dispatch.add_argument("--handed-to", default="", help="courier taking the box")
    receive = _transfer_command(commands, "receive", "reconcile receipt unit by unit")
    receive.add_argument("--received", default="", help="comma-separated intact unit ids")
    receive.add_argument("--damaged", default="", help="comma-separated damaged unit ids")
    receive.add_argument("--short", default="", help="comma-separated missing unit ids")
    receive.add_argument("--into", default=None, help="destination shelf (default: transfer site)")
    receive.add_argument("--quarantine", default=None, help="quarantine store for damaged units")
    cancel = _transfer_command(commands, "cancel", "cancel a transfer before dispatch")
    cancel.add_argument("--reason", required=True)


def register(sub: cli.SubParsers) -> None:
    transfer = sub.add_parser("transfer", help="inter-site stock transfers and site targets")
    commands = transfer.add_subparsers(dest="transfer_command", required=True)
    _register_planning(commands)
    _register_movement(commands)


def _suggest(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    component, group = _cell_filter(args)
    moves = TransferStore(store).suggestions(
        now=cli.moment_or_now(args.at, "at"), component_type=component, blood_group=group)
    cli.emit_listing(args, "suggestions", [render_values(move) for move in moves],
                 [_suggestion_line(move) for move in moves],
                 "no transfer suggestions", out=out)
    return 0 if moves else 1


def _target(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    target = TransferStore(store).set_site_target(
        args.location, ComponentType.parse(args.component_type),
        BloodGroup.parse(args.blood_group), args.target_units, actor=args.actor)
    cli.emit_record(args, "site_target", target, _target_line(target), out)
    return 0


def _targets(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    targets = TransferStore(store).list_site_targets(
        location_id=args.location, limit=args.limit, offset=args.offset)
    cli.emit_records(args, "site_targets", targets, _target_line, "no site targets", out=out)
    return 0


def _request(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    created = TransferStore(store).request_transfer(TransferRequest(
        transfer_id=args.id, from_location_id=args.from_location,
        to_location_id=args.to_location,
        component_type=ComponentType.parse(args.component_type),
        blood_group=BloodGroup.parse(args.blood_group), quantity=args.quantity,
        urgency=Urgency.parse(args.urgency), status=TransferStatus.REQUESTED,
        requested_at=cli.at_moment(args), requested_by=args.actor, notes=args.notes),
        actor=args.actor)
    return _emit_transfer(args, created, out)


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = TransferStatus.parse(args.status) if args.status else None
    transfers = TransferStore(store).list_transfers(
        status=status, from_location_id=args.from_location, to_location_id=args.to_location,
        limit=args.limit, offset=args.offset)
    cli.emit_records(args, "transfers", transfers, _transfer_line, "no transfers", out=out)
    return 0


def _emit_with_units(
    args: argparse.Namespace, store: Store, request: TransferRequest, out: TextIO
) -> int:
    units = TransferStore(store).transfer_units(request.transfer_id)
    payload: dict[str, object] = {"transfer": render_values(request),
                                  "units": [render_values(unit) for unit in units]}
    lines = [_transfer_line(request), *(_unit_line(unit) for unit in units)]
    cli.emit(args, payload, "\n".join(lines), out)
    return 0


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _emit_with_units(args, store, TransferStore(store).get_transfer(args.transfer_id), out)


def _approve(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    approved = TransferStore(store).approve_transfer(
        args.transfer_id, actor=args.actor, at=cli.at_moment(args))
    return _emit_transfer(args, approved, out)


def _pick(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    picked_at = cli.at_moment(args)
    transit = require_int_range(args.transit_hours, "transit_hours", minimum=0, maximum=24 * 30)
    arrival = (parse_datetime(args.arrives_at, "arrives_at") if args.arrives_at
               else picked_at + timedelta(hours=transit))
    picked = TransferStore(store).pick_transfer(
        args.transfer_id, actor=args.actor, at=picked_at, arrival_at=arrival,
        min_shelf_hours=args.min_shelf_hours)
    return _emit_with_units(args, store, picked, out)


def _dispatch(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    dispatched = TransferStore(store).dispatch_transfer(
        args.transfer_id, args.box, actor=args.actor, at=cli.at_moment(args),
        handed_to=args.handed_to)
    return _emit_transfer(args, dispatched, out)


def _unit_ids(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in text.split(",") if part.strip())


def _receive(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    request, outcome = TransferStore(store).receive_transfer(
        args.transfer_id, actor=args.actor, received=_unit_ids(args.received),
        damaged=_unit_ids(args.damaged), short=_unit_ids(args.short), at=cli.at_moment(args),
        into_location_id=args.into, quarantine_location_id=args.quarantine)
    payload: dict[str, object] = {
        "transfer": render_values(request),
        "reconciliation": {"received": list(outcome.received), "damaged": list(outcome.damaged),
                           "short": list(outcome.short), "complete": outcome.is_complete}}
    summary = (f"received {len(outcome.received)}, damaged {len(outcome.damaged)}, "
               f"short {len(outcome.short)} of {request.quantity}")
    cli.emit(args, payload, f"{_transfer_line(request)}\n{summary}", out)
    return 0 if outcome.is_complete else 1


def _cancel(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    cancelled = TransferStore(store).cancel_transfer(
        args.transfer_id, actor=args.actor, reason=args.reason, at=cli.at_moment(args))
    return _emit_transfer(args, cancelled, out)


run = cli.area_run({
    "suggest": _suggest, "target": _target, "targets": _targets, "request": _request,
    "list": _list, "show": _show, "approve": _approve, "pick": _pick,
    "dispatch": _dispatch, "receive": _receive, "cancel": _cancel,
}, "transfer_command")

AREA = cli.DbArea("transfer", register, run)
