"""Dispatch commands: issue, cold-chain transport, and returns.

Exit codes: ``shipment-deliver`` exits 1 when an excursion quarantined
the units, and ``return-record`` exits 1 when the return was refused
for re-entry (the return itself is still recorded).
"""

from __future__ import annotations

import argparse
from datetime import datetime
from typing import TextIO

from veinline.cli.common import DATETIME_HELP, DbArea, SubParsers, add_page_arguments, emit, log
from veinline.components import DiscardReason
from veinline.delivery_store import DeliveryStore
from veinline.issue_store import IssueNote, IssueStore
from veinline.records import render_values
from veinline.return_store import ReturnStore, UnitReturn
from veinline.shipment_records import Shipment
from veinline.store import Store
from veinline.timeutil import parse_datetime, utc_now
from veinline.transport import ShipmentStatus
from veinline.transport_store import TransportStore


def _moment(args: argparse.Namespace) -> datetime:
    return parse_datetime(args.at, "at") if args.at else utc_now()


def _issue_line(issue: IssueNote) -> str:
    return f"{issue.issue_id}\t{issue.order_id}\t{issue.hospital_id}\t{issue.issued_by}"


def _shipment_line(shipment: Shipment) -> str:
    return (
        f"{shipment.shipment_id}\t{shipment.status.value}\t{shipment.hospital_id}"
        f"\tbox {shipment.box_location_id}"
    )


def _return_line(record: UnitReturn) -> str:
    return (
        f"{record.return_id}\t{record.unit_id}\t{record.outcome}"
        f"\t{record.reason_code}\t{record.status}"
    )


def register(sub: SubParsers) -> None:
    dispatch = sub.add_parser("dispatch", help="issue, transport, and returns")
    commands = dispatch.add_subparsers(dest="dispatch_command", required=True)
    issue = commands.add_parser("issue", help="issue reserved units for an order")
    issue.add_argument("order_id")
    issue.add_argument("--id", default=None, help="issue note identifier")
    issue.add_argument(
        "--allocation",
        action="append",
        default=None,
        help="issue only this allocation (repeatable)",
    )
    issue.add_argument("--at", default=None, help=DATETIME_HELP)
    issue.add_argument("--notes", default="")
    issues = commands.add_parser("issues", help="list issue notes")
    issues.add_argument("--order", default=None)
    issues.add_argument("--hospital", default=None)
    add_page_arguments(issues)
    _register_shipment(commands)


def _register_shipment(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    pack = commands.add_parser("shipment-pack", help="pack issued units into a transport box")
    pack.add_argument("issue_id")
    pack.add_argument("--box", required=True, help="transport box location identifier")
    pack.add_argument("--id", default=None, help="shipment identifier")
    pack.add_argument("--unit", action="append", default=None, help="pack only this unit")
    pack.add_argument("--at", default=None, help=DATETIME_HELP)
    pack.add_argument("--notes", default="")
    send = commands.add_parser("shipment-dispatch", help="dispatch a packed shipment")
    send.add_argument("shipment_id")
    send.add_argument("--handed-to", required=True, help="courier taking custody")
    send.add_argument("--at", default=None, help=DATETIME_HELP)
    handover = commands.add_parser("shipment-handover", help="record a custody handover")
    handover.add_argument("shipment_id")
    handover.add_argument("--handed-to", required=True)
    handover.add_argument("--at", default=None, help=DATETIME_HELP)
    temperature = commands.add_parser("shipment-temperature", help="record a logger reading")
    temperature.add_argument("shipment_id")
    temperature.add_argument("--celsius", type=float, required=True)
    temperature.add_argument("--at", default=None, help=DATETIME_HELP)
    deliver = commands.add_parser("shipment-deliver", help="confirm delivery at the hospital")
    deliver.add_argument("shipment_id")
    deliver.add_argument("--received-by", required=True)
    deliver.add_argument("--at", default=None, help=DATETIME_HELP)
    cancel = commands.add_parser("shipment-cancel", help="cancel a packed shipment")
    cancel.add_argument("shipment_id")
    cancel.add_argument("--reason", required=True)
    cancel.add_argument("--at", default=None, help=DATETIME_HELP)
    show = commands.add_parser("shipment-show", help="show a shipment and custody trail")
    show.add_argument("shipment_id")
    shipments = commands.add_parser("shipments", help="list shipments")
    shipments.add_argument("--hospital", default=None)
    shipments.add_argument("--status", default=None)
    add_page_arguments(shipments)
    _register_returns(commands)


def _register_returns(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    record = commands.add_parser("return-record", help="record a unit returned from a hospital")
    record.add_argument("unit_id")
    record.add_argument("--seal-intact", action="store_true", help="seal was intact on return")
    record.add_argument("--min-celsius", type=float, default=None)
    record.add_argument("--max-celsius", type=float, default=None)
    record.add_argument("--id", default=None, help="return identifier")
    record.add_argument("--at", default=None, help=DATETIME_HELP)
    record.add_argument("--notes", default="")
    release = commands.add_parser("return-release", help="re-release an accepted return to stock")
    release.add_argument("return_id")
    release.add_argument("--location", required=True, help="storage location identifier")
    release.add_argument("--at", default=None, help=DATETIME_HELP)
    discard = commands.add_parser("return-discard", help="discard a returned unit")
    discard.add_argument("return_id")
    discard.add_argument("--reason", required=True, help="discard reason code")
    discard.add_argument("--notes", default="")
    discard.add_argument("--at", default=None, help=DATETIME_HELP)
    returns = commands.add_parser("returns", help="list unit returns")
    returns.add_argument("--hospital", default=None)
    returns.add_argument("--status", default=None, help="pending_release, released, discarded")
    add_page_arguments(returns)


def _issue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = IssueStore(store).issue_order(
        args.order_id,
        actor=args.actor,
        at=_moment(args),
        allocation_ids=tuple(args.allocation) if args.allocation else None,
        issue_id=args.id,
        notes=args.notes,
    )
    log.info("issue.created", issue_id=outcome.issue.issue_id, actor=args.actor)
    payload: dict[str, object] = {
        "issue": render_values(outcome.issue),
        "units": [item.unit_id for item in outcome.allocations],
        "order_status": outcome.order.order.status.value,
    }
    emit(args, payload, _issue_line(outcome.issue), out)
    return 0


def _issues(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    found = IssueStore(store).list_issues(
        order_id=args.order, hospital_id=args.hospital, limit=args.limit, offset=args.offset
    )
    payload = {"issues": [render_values(item) for item in found], "count": len(found)}
    emit(args, payload, "\n".join(_issue_line(item) for item in found) or "no issues found", out)
    return 0


def _pack(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    shipment = TransportStore(store).pack_shipment(
        args.issue_id,
        args.box,
        actor=args.actor,
        at=_moment(args),
        shipment_id=args.id,
        unit_ids=tuple(args.unit) if args.unit else None,
        notes=args.notes,
    )
    emit(args, {"shipment": render_values(shipment)}, _shipment_line(shipment), out)
    return 0


def _dispatch(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    shipment = TransportStore(store).dispatch_shipment(
        args.shipment_id, actor=args.actor, handed_to=args.handed_to, at=_moment(args)
    )
    emit(args, {"shipment": render_values(shipment)}, _shipment_line(shipment), out)
    return 0


def _handover(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    shipment = TransportStore(store).handover_shipment(
        args.shipment_id, actor=args.actor, handed_to=args.handed_to, at=_moment(args)
    )
    emit(args, {"shipment": render_values(shipment)}, _shipment_line(shipment), out)
    return 0


def _temperature(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    observation = DeliveryStore(store).record_temperature(
        args.shipment_id, observed_at=_moment(args), celsius=args.celsius, actor=args.actor
    )
    payload = {
        "shipment_id": args.shipment_id,
        "observed_at": observation.observed_at.isoformat(),
        "celsius": observation.celsius,
    }
    emit(args, payload, f"{args.shipment_id}\t{observation.celsius} C", out)
    return 0


def _deliver(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = DeliveryStore(store).deliver_shipment(
        args.shipment_id, actor=args.actor, received_by=args.received_by, at=_moment(args)
    )
    payload = {
        "shipment": render_values(outcome.shipment),
        "excursion": outcome.excursion,
        "quarantined_unit_ids": list(outcome.quarantined_unit_ids),
        "assessments": [render_values(item) for item in outcome.assessments],
    }
    text = _shipment_line(outcome.shipment)
    if outcome.excursion:
        text += f"\tEXCURSION: {len(outcome.quarantined_unit_ids)} units quarantined"
    emit(args, payload, text, out)
    return 1 if outcome.excursion else 0


def _cancel(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    shipment = TransportStore(store).cancel_shipment(
        args.shipment_id, actor=args.actor, reason=args.reason, at=_moment(args)
    )
    emit(args, {"shipment": render_values(shipment)}, _shipment_line(shipment), out)
    return 0


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    transport = TransportStore(store)
    shipment = transport.get_shipment(args.shipment_id)
    units = transport.shipment_units(args.shipment_id)
    custody = transport.custody_trail(args.shipment_id)
    payload: dict[str, object] = {
        "shipment": render_values(shipment),
        "units": [unit.unit_id for unit in units],
        "custody": [render_values(event) for event in custody],
    }
    lines = [_shipment_line(shipment)]
    lines += [f"{event.kind.value}\t{event.actor}\t{event.handed_to}" for event in custody]
    emit(args, payload, "\n".join(lines), out)
    return 0


def _shipments(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = ShipmentStatus.parse(args.status) if args.status else None
    found = TransportStore(store).list_shipments(
        hospital_id=args.hospital, status=status, limit=args.limit, offset=args.offset
    )
    payload = {"shipments": [render_values(item) for item in found], "count": len(found)}
    text = "\n".join(_shipment_line(item) for item in found)
    emit(args, payload, text or "no shipments found", out)
    return 0


def _return_record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = ReturnStore(store).record_return(
        args.unit_id,
        actor=args.actor,
        returned_at=_moment(args),
        seal_intact=args.seal_intact,
        minimum_celsius=args.min_celsius,
        maximum_celsius=args.max_celsius,
        return_id=args.id,
        notes=args.notes,
    )
    emit(args, {"return": render_values(record)}, _return_line(record), out)
    return 0 if record.accepted else 1


def _return_release(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = ReturnStore(store).release_return(
        args.return_id, args.location, actor=args.actor, at=_moment(args)
    )
    emit(args, {"return": render_values(record)}, _return_line(record), out)
    return 0


def _return_discard(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = ReturnStore(store).discard_return(
        args.return_id,
        actor=args.actor,
        reason=DiscardReason.parse(args.reason),
        notes=args.notes,
        at=_moment(args),
    )
    emit(args, {"return": render_values(record)}, _return_line(record), out)
    return 0


def _returns(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    found = ReturnStore(store).list_returns(
        hospital_id=args.hospital, status=args.status, limit=args.limit, offset=args.offset
    )
    payload = {"returns": [render_values(item) for item in found], "count": len(found)}
    emit(args, payload, "\n".join(_return_line(item) for item in found) or "no returns found", out)
    return 0


_HANDLERS = {
    "issue": _issue,
    "issues": _issues,
    "shipment-pack": _pack,
    "shipment-dispatch": _dispatch,
    "shipment-handover": _handover,
    "shipment-temperature": _temperature,
    "shipment-deliver": _deliver,
    "shipment-cancel": _cancel,
    "shipment-show": _show,
    "shipments": _shipments,
    "return-record": _return_record,
    "return-release": _return_release,
    "return-discard": _return_discard,
    "returns": _returns,
}


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _HANDLERS[args.dispatch_command](args, store, out)


AREA = DbArea("dispatch", register, run)
