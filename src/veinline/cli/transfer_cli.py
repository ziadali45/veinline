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
from typing import TextIO

from veinline.blood import BloodGroup, ComponentType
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
    emit_record,
    emit_records,
    moment_or_now,
)
from veinline.orders import Urgency
from veinline.records import render_values
from veinline.store import Store
from veinline.transfer_store import TransferStore
from veinline.transfers import (
    SiteStockTarget,
    TransferRequest,
    TransferStatus,
    TransferSuggestion,
    TransferUnit,
)


def _transfer_line(request: TransferRequest) -> str:
    return (f"{request.transfer_id}\t{request.status.value}\t{request.quantity} "
            f"{request.component_type.value} {request.blood_group.value}\t"
            f"{request.from_location_id} -> {request.to_location_id}\t{request.urgency.value}")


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


def _add_cell_arguments(parser: argparse.ArgumentParser, *, required: bool) -> None:
    parser.add_argument("--component-type", required=required, default=None,
                        help="whole_blood, red_cells, plasma, platelets, cryoprecipitate")
    parser.add_argument("--blood-group", required=required, default=None, help="e.g. O-")


def register(sub: SubParsers) -> None:
    transfer = sub.add_parser("transfer", help="inter-site stock transfers and site targets")
    commands = transfer.add_subparsers(dest="transfer_command", required=True)
    suggest = commands.add_parser("suggest", help="propose exact moves between sites")
    _add_cell_arguments(suggest, required=False)
    add_at_argument(suggest)
    target = commands.add_parser("target", help="set one site's stock target for a cell")
    target.add_argument("--location", required=True, help="site location identifier")
    _add_cell_arguments(target, required=True)
    target.add_argument("--target-units", type=int, required=True)
    targets = commands.add_parser("targets", help="list site stock targets")
    targets.add_argument("--location", default=None)
    add_page_arguments(targets)
    request = commands.add_parser("request", help="request a transfer between two sites")
    request.add_argument("--id", required=True, help="unique transfer identifier")
    request.add_argument("--from", dest="from_location", required=True, help="source site")
    request.add_argument("--to", dest="to_location", required=True, help="destination site")
    _add_cell_arguments(request, required=True)
    request.add_argument("--quantity", type=int, required=True)
    request.add_argument("--urgency", default="routine", help="routine, urgent, or emergency")
    add_notes_argument(request)
    add_at_argument(request)
    listing = commands.add_parser("list", help="list transfer requests")
    listing.add_argument("--status", default=None)
    listing.add_argument("--from", dest="from_location", default=None)
    listing.add_argument("--to", dest="to_location", default=None)
    add_page_arguments(listing)
    show = commands.add_parser("show", help="show one transfer and its units")
    show.add_argument("transfer_id")


def _suggest(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    component = ComponentType.parse(args.component_type) if args.component_type else None
    group = BloodGroup.parse(args.blood_group) if args.blood_group else None
    moves = TransferStore(store).suggestions(
        now=moment_or_now(args.at, "at"), component_type=component, blood_group=group)
    emit_listing(args, "suggestions", [render_values(move) for move in moves],
                 [_suggestion_line(move) for move in moves],
                 "no transfer suggestions", out=out)
    return 0 if moves else 1


def _target(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    target = TransferStore(store).set_site_target(
        args.location, ComponentType.parse(args.component_type),
        BloodGroup.parse(args.blood_group), args.target_units, actor=args.actor)
    emit_record(args, "site_target", target, _target_line(target), out)
    return 0


def _targets(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    targets = TransferStore(store).list_site_targets(
        location_id=args.location, limit=args.limit, offset=args.offset)
    emit_records(args, "site_targets", targets, _target_line, "no site targets", out=out)
    return 0


def _request(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    created = TransferStore(store).request_transfer(TransferRequest(
        transfer_id=args.id, from_location_id=args.from_location,
        to_location_id=args.to_location,
        component_type=ComponentType.parse(args.component_type),
        blood_group=BloodGroup.parse(args.blood_group), quantity=args.quantity,
        urgency=Urgency.parse(args.urgency), status=TransferStatus.REQUESTED,
        requested_at=at_moment(args), requested_by=args.actor, notes=args.notes),
        actor=args.actor)
    emit_record(args, "transfer", created, _transfer_line(created), out)
    return 0


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = TransferStatus.parse(args.status) if args.status else None
    transfers = TransferStore(store).list_transfers(
        status=status, from_location_id=args.from_location, to_location_id=args.to_location,
        limit=args.limit, offset=args.offset)
    emit_records(args, "transfers", transfers, _transfer_line, "no transfers", out=out)
    return 0


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    transfers = TransferStore(store)
    request = transfers.get_transfer(args.transfer_id)
    units = transfers.transfer_units(args.transfer_id)
    payload: dict[str, object] = {"transfer": render_values(request),
                                  "units": [render_values(unit) for unit in units]}
    lines = [_transfer_line(request), *(_unit_line(unit) for unit in units)]
    emit(args, payload, "\n".join(lines), out)
    return 0


run = area_run({
    "suggest": _suggest, "target": _target, "targets": _targets, "request": _request,
    "list": _list, "show": _show,
}, "transfer_command")

AREA = DbArea("transfer", register, run)
