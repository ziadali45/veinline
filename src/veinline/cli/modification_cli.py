"""Component modification commands: order, decide, perform, report.

``request`` prescribes one modification of one unit with its exact
parameters, ``approve``/``reject`` decide it under segregation (the
approver is never the requester), ``start`` and ``complete`` perform
it -- completion caps the unit expiry and, for aliquoting, writes
the child units. ``show`` reports an order with its aliquots and
standing (exit 1 while an open order can no longer be performed),
``list`` pages orders, and ``summary`` counts them (exit 1 while an
open order is overdue). Bad input exits 2; nothing is clamped.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import TextIO

from veinline import modification as md
from veinline.cli import common as cli
from veinline.component_store import ComponentStore
from veinline.failures import reject
from veinline.modification_store import ModificationStore
from veinline.records import render_values
from veinline.store import Store, require_actor

_TYPES = cli.enum_help(md.ModificationType)
_STATUSES = cli.enum_help(md.OrderStatus)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "modification",
                                 "component modification orders")
    request = commands.add_parser("request", help="prescribe a modification")
    request.add_argument("order_id")
    request.add_argument("--unit", required=True, help="component unit identifier")
    request.add_argument("--type", required=True, dest="modification_type",
                         help=_TYPES)
    request.add_argument("--dose-gy", type=int, default=0,
                         help="irradiation dose in Gy, 25..50")
    request.add_argument("--wash-cycles", type=int, default=0,
                         help="washing cycles, 1..3")
    request.add_argument("--target-volume-ml", type=int, default=0,
                         help="volume-reduction target volume in ml")
    request.add_argument("--aliquots", default="",
                         help="aliquot volumes in ml, comma-separated")
    request.add_argument("--open-system", action="store_true",
                         help="open-system work; expiry caps at 24 hours")
    request.add_argument("--filter-lot", default="",
                         help="leukodepletion filter lot identifier")
    cli.add_mutation_arguments(request)
    for verb, help_text in (("approve", "approve a requested order"),
                            ("start", "begin an approved order")):
        cli.add_command(commands, verb, help_text, "order_id", mutation=True)
    for verb in ("reject", "cancel"):
        parser = commands.add_parser(verb, help=f"{verb} an open order")
        parser.add_argument("order_id")
        parser.add_argument("--reason", required=True, help="stated reason")
        cli.add_mutation_arguments(parser)
    complete = commands.add_parser(
        "complete", help="complete an in-progress order onto the unit")
    complete.add_argument("order_id")
    complete.add_argument("--residual-leukocytes", type=int, default=0,
                          help="measured residual leukocytes (leukodepletion)")
    cli.add_mutation_arguments(complete)
    cli.add_command(commands, "show", "show an order; exit 1 when open but not actionable",
                    "order_id", at=True)
    listing = commands.add_parser("list", help="list modification orders")
    listing.add_argument("--status", default=None, help=_STATUSES)
    listing.add_argument("--type", default=None, dest="modification_type",
                         help=_TYPES)
    listing.add_argument("--unit", default=None, help="component unit identifier")
    cli.add_page_arguments(listing)
    cli.add_command(commands, "summary", "count orders; exit 1 while an open order is overdue",
                    at=True)


def _aliquots(text: str) -> tuple[int, ...]:
    if not text.strip():
        return ()
    volumes: list[int] = []
    for part in text.split(","):
        try:
            volumes.append(int(part.strip()))
        except ValueError:
            reject(f"aliquot volume {part!r} is not a whole number of ml",
                   "bad_aliquot_volume")
    return tuple(volumes)


def _line(order: md.ModificationOrder) -> str:
    expiry = (order.modified_expires_at or order.original_expires_at)
    return (f"{order.order_id}\t{order.modification_type.value}"
            f"\tunit {order.unit_id} {order.component_type.value}"
            f"\t{order.status.value}\texpiry {expiry.isoformat()}")


def _request(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    require_actor(args.actor)
    at = cli.at_moment(args)
    unit = ComponentStore(store).get_unit(args.unit)
    order = md.ModificationOrder(
        order_id=args.order_id, unit_id=unit.unit_id,
        component_type=unit.component_type,
        modification_type=md.ModificationType.parse(args.modification_type),
        requested_by=args.actor, requested_at=at,
        collected_at=unit.collected_at, original_expires_at=unit.expires_at,
        parent_volume_ml=unit.volume_ml, dose_gy=args.dose_gy,
        wash_cycles=args.wash_cycles, target_volume_ml=args.target_volume_ml,
        aliquot_volumes_ml=_aliquots(args.aliquots),
        open_system=args.open_system, filter_lot=args.filter_lot,
        actor=args.actor, notes=args.notes)
    stored = ModificationStore(store).request(order, at=at, actor=args.actor)
    return cli.emit_record(args, "order", stored, _line(stored), out)


def _move(verb: str, *, reason: bool = False) -> cli.Handler:
    def call(args: argparse.Namespace, store: Store) -> md.ModificationOrder:
        area = ModificationStore(store)
        moves: dict[str, Callable[..., md.ModificationOrder]] = {
            "approve": area.approve, "reject": area.reject,
            "cancel": area.cancel, "start": area.start}
        extra = {"reason": args.reason} if reason else {}
        return moves[verb](args.order_id, actor=args.actor, at=cli.at_moment(args), **extra)

    return cli.record_handler("order", _line, call)


_approve = _move("approve")
_reject = _move("reject", reason=True)
_cancel = _move("cancel", reason=True)
_start = _move("start")


def _complete(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = ModificationStore(store)
    moved = area.complete(args.order_id, actor=args.actor,
                          at=cli.at_moment(args),
                          residual_leukocytes=args.residual_leukocytes)
    children = area.aliquots(args.order_id)
    payload: dict[str, object] = {
        "order": render_values(moved),
        "aliquots": [render_values(child) for child in children]}
    text = _line(moved)
    if children:
        text += (f"\taliquots {','.join(child.aliquot_id for child in children)}"
                 f"\tresidual {moved.residual_ml}ml")
    return cli.emit(args, payload, text, out)


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = ModificationStore(store)
    order = area.get(args.order_id)
    judged = area.standing(args.order_id, at=cli.at_moment(args))
    children = area.aliquots(args.order_id)
    payload: dict[str, object] = {
        "order": render_values(order),
        "aliquots": [render_values(child) for child in children],
        "standing": {"actionable": judged.actionable,
                     "remaining_hours": cli.fraction_payload(
                         judged.remaining_hours),
                     "reason_codes": list(judged.reason_codes)}}
    text = _line(order) + f"\treasons {','.join(judged.reason_codes) or '-'}"
    ok = judged.actionable or not order.status.is_open
    return cli.emit_verdict(args, payload, text, out, ok=ok)


_list = cli.list_handler(
    "orders",
    lambda args, store: ModificationStore(store).list_orders(
        status=cli.parse_or_none(md.OrderStatus, args.status),
        modification_type=cli.parse_or_none(md.ModificationType, args.modification_type),
        unit_id=args.unit, **cli.page_kwargs(args)),
    _line, "no modification orders")


_summary = cli.summary_handler(
    lambda args, store: ModificationStore(store).summary(at=cli.at_moment(args)),
    lambda counted: {"by_status": counted.by_status, "by_type": counted.by_type,
                     "open_orders": counted.open_orders, "overdue_open": counted.overdue_open,
                     "aliquots": counted.aliquots, "aliquot_volume_ml": counted.aliquot_volume_ml,
                     "residual_ml": counted.residual_ml},
    lambda counted: (f"open {counted.open_orders}\toverdue {counted.overdue_open}"
                     f"\taliquots {counted.aliquots} ({counted.aliquot_volume_ml}ml)"
                     f"\tresidual {counted.residual_ml}ml"),
    lambda counted: counted.overdue_open == 0)


AREA = cli.DbArea("modification", register, cli.area_run(
    {"request": _request, "approve": _approve, "reject": _reject,
     "cancel": _cancel, "start": _start, "complete": _complete,
     "show": _show, "list": _list, "summary": _summary},
    "modification_command"))
