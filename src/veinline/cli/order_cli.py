"""Hospital order commands: intake, allocation, and crossmatching.

Exit codes: ``allocate`` exits 1 when any line is short (the shortage
is in the payload, never silent), ``expire-reservations`` exits 1 when
reservations lapsed. Order lines are given as repeated ``--line``
specs: ``component:group:patient_ref:quantity`` followed by optional
``:antigen=K``, ``:irradiated``, ``:washed``, ``:screen-negative``,
and ``:group-confirmed`` tokens.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from typing import TextIO

from veinline.allocation import Allocation, AllocationStatus, UnitAntigenResult
from veinline.allocation_store import AllocationStore
from veinline.antigen_store import AntigenStore
from veinline.blood import BloodGroup, ComponentType
from veinline.cli.common import (
    DATETIME_HELP,
    DbArea,
    SubParsers,
    add_at_argument,
    add_notes_argument,
    add_page_arguments,
    at_moment,
    emit,
    emit_record,
    emit_records,
    log,
    moment_or_now,
)
from veinline.crossmatch import CrossmatchResult
from veinline.crossmatch_store import CrossmatchStore
from veinline.failures import reject
from veinline.order_store import OrderDetail, OrderStore
from veinline.orders import HospitalOrder, OrderLine, OrderStatus, Urgency
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_datetime

LINE_HELP = "component:group:patient_ref:quantity[:antigen=K][:irradiated][:washed]"
_LINE_FIELDS = 4


def parse_line_spec(spec: str, *, order_id: str, index: int, required_by: datetime) -> OrderLine:
    parts = spec.split(":")
    if len(parts) < _LINE_FIELDS:
        reject(f"order line {spec!r} must look like {LINE_HELP}", "bad_order_line")
    component, group, patient_ref, quantity_text = parts[:_LINE_FIELDS]
    try:
        quantity = int(quantity_text)
    except ValueError:
        reject(f"order line quantity {quantity_text!r} is not a number", "bad_order_line")
    antigens: list[str] = []
    flags: dict[str, bool] = {}
    for token in parts[_LINE_FIELDS:]:
        if token.startswith("antigen="):
            antigens.append(token.removeprefix("antigen="))
        elif token in ("irradiated", "washed", "screen-negative", "group-confirmed"):
            flags[token] = True
        else:
            reject(f"unknown order line token {token!r}", "bad_order_line")
    return OrderLine(
        line_id=f"{order_id}-L{index}",
        order_id=order_id,
        component_type=ComponentType.parse(component),
        patient_group=BloodGroup.parse(group),
        patient_ref=patient_ref,
        quantity=quantity,
        required_by=required_by,
        antibody_screen_negative=flags.get("screen-negative", False),
        patient_group_confirmed=flags.get("group-confirmed", False),
        required_antigens=tuple(antigens),
        irradiated_required=flags.get("irradiated", False),
        washed_required=flags.get("washed", False),
    )


def _order_payload(detail: OrderDetail) -> dict[str, object]:
    lines: list[dict[str, object]] = []
    for line in detail.lines:
        progress = detail.progress_for(line.line_id)
        lines.append(
            render_values(
                line,
                allocated=progress.allocated,
                issued=progress.issued,
                shortfall=progress.shortfall,
            )
        )
    return {"order": render_values(detail.order), "lines": lines}


def _order_line(detail: OrderDetail) -> str:
    order = detail.order
    units = sum(line.quantity for line in detail.lines)
    return (
        f"{order.order_id}\t{order.hospital_id}\t{order.status.value}"
        f"\t{order.urgency.value}\t{units} units"
    )


def _order_summary_line(order: HospitalOrder) -> str:
    return f"{order.order_id}\t{order.hospital_id}\t{order.status.value}\t{order.urgency.value}"


def _allocation_line(allocation: Allocation) -> str:
    kind = "exact" if allocation.exact_group else "substitute"
    return (
        f"{allocation.allocation_id}\t{allocation.unit_id}\t{allocation.status.value}"
        f"\t{kind}\tfor {allocation.line_id}"
    )


def register(sub: SubParsers) -> None:
    order = sub.add_parser("order", help="hospital orders, allocation, crossmatch")
    commands = order.add_subparsers(dest="order_command", required=True)
    place = commands.add_parser("place", help="place a hospital order")
    place.add_argument("--id", required=True, help="unique order identifier")
    place.add_argument("--hospital", required=True, help="hospital identifier")
    place.add_argument("--urgency", default="routine", help="routine, urgent, or emergency")
    place.add_argument("--placed-at", default=None, help=DATETIME_HELP)
    place.add_argument("--required-by", required=True, help=DATETIME_HELP)
    place.add_argument("--placed-by", required=True, help="who placed the order at the hospital")
    place.add_argument("--line", action="append", required=True, help=LINE_HELP)
    add_notes_argument(place)
    listing = commands.add_parser("list", help="list orders")
    listing.add_argument("--hospital", default=None)
    listing.add_argument("--status", default=None)
    listing.add_argument("--urgency", default=None)
    add_page_arguments(listing)
    show = commands.add_parser("show", help="show one order with line progress")
    show.add_argument("order_id")
    cancel = commands.add_parser("cancel", help="cancel an order, releasing reservations")
    cancel.add_argument("order_id")
    cancel.add_argument("--reason", required=True)
    add_at_argument(cancel)
    _register_allocation(commands)


def _register_allocation(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    allocate = commands.add_parser("allocate", help="reserve units for an order")
    allocate.add_argument("order_id")
    add_at_argument(allocate)
    allocations = commands.add_parser("allocations", help="list allocations")
    allocations.add_argument("--order", default=None)
    allocations.add_argument("--status", default=None)
    add_page_arguments(allocations)
    release = commands.add_parser("release", help="release one reservation")
    release.add_argument("allocation_id")
    release.add_argument("--reason", required=True)
    add_at_argument(release)
    expire = commands.add_parser("expire-reservations", help="release lapsed reservations")
    add_at_argument(expire)
    crossmatch = commands.add_parser("crossmatch", help="record a serological crossmatch")
    crossmatch.add_argument("allocation_id")
    crossmatch.add_argument(
        "--result", required=True, help="compatible, incompatible, inconclusive"
    )
    crossmatch.add_argument("--performed-at", default=None, help=DATETIME_HELP)
    crossmatch.add_argument("--performed-by", required=True)
    electronic = commands.add_parser(
        "electronic-issue", help="compute electronic issue eligibility"
    )
    electronic.add_argument("allocation_id")
    add_at_argument(electronic)
    antigen = commands.add_parser("antigen", help="record a unit antigen typing result")
    antigen.add_argument("unit_id")
    antigen.add_argument("--antigen", required=True, help="for example K, c, Fya")
    antigen.add_argument("--result", required=True, help="negative or positive")
    antigen.add_argument("--tested-at", default=None, help=DATETIME_HELP)
    antigen.add_argument("--tested-by", required=True)
    antigens = commands.add_parser("antigens", help="list antigen results for a unit")
    antigens.add_argument("unit_id")


def _place(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    placed_at = moment_or_now(args.placed_at, "placed-at")
    required_by = parse_datetime(args.required_by, "required-by")
    lines = tuple(
        parse_line_spec(spec, order_id=args.id, index=index + 1, required_by=required_by)
        for index, spec in enumerate(args.line)
    )
    detail = OrderStore(store).place_order(
        HospitalOrder(
            order_id=args.id,
            hospital_id=args.hospital,
            status=OrderStatus.PLACED,
            urgency=Urgency.parse(args.urgency),
            placed_at=placed_at,
            required_by=required_by,
            placed_by=args.placed_by,
            notes=args.notes,
        ),
        lines,
        actor=args.actor,
    )
    log.info("order.placed", order_id=args.id, hospital_id=args.hospital, actor=args.actor)
    emit(args, _order_payload(detail), _order_line(detail), out)
    return 0


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    orders = OrderStore(store).list_orders(
        hospital_id=args.hospital,
        status=OrderStatus.parse(args.status) if args.status else None,
        urgency=Urgency.parse(args.urgency) if args.urgency else None,
        limit=args.limit,
        offset=args.offset,
    )
    emit_records(args, "orders", orders, _order_summary_line, "no orders found", out=out)
    return 0


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    detail = OrderStore(store).get_order(args.order_id)
    lines = [_order_line(detail)]
    for line in detail.lines:
        progress = detail.progress_for(line.line_id)
        lines.append(
            f"{line.line_id}\t{line.component_type.value}\t{line.patient_group.value}"
            f"\t{line.patient_ref}\t{progress.issued}/{line.quantity} issued"
            f"\t{progress.allocated} reserved"
        )
    emit(args, _order_payload(detail), "\n".join(lines), out)
    return 0


def _cancel(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    detail = OrderStore(store).cancel_order(
        args.order_id, actor=args.actor, reason=args.reason, at=at_moment(args)
    )
    emit(args, _order_payload(detail), _order_line(detail), out)
    return 0


def _allocate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = AllocationStore(store).allocate_order(
        args.order_id, actor=args.actor, at=at_moment(args)
    )
    payload: dict[str, object] = {
        "order": render_values(outcome.order.order),
        "allocations": [render_values(item) for item in outcome.allocations],
        "shortages": [render_values(item) for item in outcome.shortages],
        "complete": outcome.complete,
    }
    lines = [_allocation_line(item) for item in outcome.allocations]
    for shortage in outcome.shortages:
        if shortage.shortfall:
            lines.append(f"SHORT {shortage.line_id}: {shortage.shortfall} units short")
    emit(args, payload, "\n".join(lines) or "nothing allocated", out)
    return 0 if outcome.complete else 1


def _allocations(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = AllocationStatus.parse(args.status) if args.status else None
    found = AllocationStore(store).list_allocations(
        order_id=args.order, status=status, limit=args.limit, offset=args.offset
    )
    emit_records(args, "allocations", found, _allocation_line, "no allocations found", out=out)
    return 0


def _release(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    released = AllocationStore(store).release_allocation(
        args.allocation_id, actor=args.actor, reason=args.reason, at=at_moment(args)
    )
    emit_record(args, "allocation", released, _allocation_line(released), out)
    return 0


def _expire(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    lapsed = AllocationStore(store).expire_reservations(actor=args.actor, at=at_moment(args))
    emit_records(args, "expired", lapsed, _allocation_line, "no reservations lapsed", out=out)
    return 1 if lapsed else 0


def _crossmatch(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    performed = moment_or_now(args.performed_at, "performed-at")
    record = CrossmatchStore(store).record_crossmatch(
        args.allocation_id,
        result=CrossmatchResult.parse(args.result),
        performed_at=performed,
        performed_by=args.performed_by,
        actor=args.actor,
        now=performed,
    )
    text = f"{record.crossmatch_id}\t{record.unit_id}\t{record.result.value}"
    emit_record(args, "crossmatch", record, text, out)
    return 1 if record.result is CrossmatchResult.INCOMPATIBLE else 0


def _electronic(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = CrossmatchStore(store).electronic_issue(
        args.allocation_id, actor=args.actor, at=at_moment(args)
    )
    text = f"{record.crossmatch_id}\t{record.unit_id}\telectronic issue approved"
    emit_record(args, "crossmatch", record, text, out)
    return 0


def _antigen(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    if args.result not in ("negative", "positive"):
        reject("antigen result must be negative or positive", "bad_antigen_result")
    tested = moment_or_now(args.tested_at, "tested-at")
    result = AntigenStore(store).record_antigen_result(
        UnitAntigenResult(
            unit_id=args.unit_id,
            antigen=args.antigen,
            negative=args.result == "negative",
            tested_at=tested,
            tested_by=args.tested_by,
        ),
        actor=args.actor,
    )
    line = f"{result.unit_id}\t{result.antigen}\t{args.result}"
    emit_record(args, "antigen_result", result, line, out)
    return 0


def _antigens(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    results = AntigenStore(store).antigen_results(args.unit_id)
    payload = {
        "unit_id": args.unit_id,
        "antigen_results": [render_values(item) for item in results],
        "count": len(results),
    }
    text = "\n".join(
        f"{item.antigen}\t{'negative' if item.negative else 'positive'}" for item in results
    )
    emit(args, payload, text or f"no antigen results for {args.unit_id}", out)
    return 0


_HANDLERS = {
    "place": _place,
    "list": _list,
    "show": _show,
    "cancel": _cancel,
    "allocate": _allocate,
    "allocations": _allocations,
    "release": _release,
    "expire-reservations": _expire,
    "crossmatch": _crossmatch,
    "electronic-issue": _electronic,
    "antigen": _antigen,
    "antigens": _antigens,
}


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _HANDLERS[args.order_command](args, store, out)


AREA = DbArea("order", register, run)
