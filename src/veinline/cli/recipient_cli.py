"""Recipient, transfusion, and trace commands.

Three top-level areas share this module: ``recipient`` registers the
opaque patient reference, ``transfusion`` records what happened to an
issued unit at the hospital, and ``trace`` answers vein-to-vein
questions in both directions. Recording a stopped or
suspected-adverse transfusion exits 1: the record is stored, but the
answer is a negative one haemovigilance must see.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from typing import TextIO

from veinline.blood import BloodGroup
from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_datetime_argument,
    add_notes_argument,
    add_page_arguments,
    at_moment,
    emit,
    emit_record,
    emit_records,
    log,
    moment_or_now,
)
from veinline.recipient_store import DonorTrace, RecipientStore, UnitChain
from veinline.recipients import Recipient, TransfusionOutcome, TransfusionRecord
from veinline.records import render_values
from veinline.store import Store


def _recipient_line(recipient: Recipient) -> str:
    antibodies = ",".join(recipient.known_antibodies)
    history = f"antibodies {antibodies}" if antibodies else (
        "antibody history" if recipient.antibody_history else "no antibody history")
    return f"{recipient.recipient_ref}\t{recipient.blood_group.value}\t{history}"


def _transfusion_line(record: TransfusionRecord) -> str:
    return (f"{record.transfusion_id}\t{record.unit_id}\t{record.recipient_ref}"
            f"\t{record.hospital_id}\t{record.outcome.value}\t{record.volume_ml}ml"
            f"\t{record.transfused_at.isoformat()}")


def _listing(commands: argparse._SubParsersAction[argparse.ArgumentParser],
             help_text: str) -> argparse.ArgumentParser:
    listing = commands.add_parser("list", help=help_text)
    add_page_arguments(listing)
    return listing


def register_recipient(sub: SubParsers) -> None:
    recipient = sub.add_parser("recipient", help="opaque recipient references")
    commands = recipient.add_subparsers(dest="recipient_command", required=True)
    add = commands.add_parser("add", help="register a recipient reference")
    add.add_argument("--ref", required=True, help="hospital patient reference, never a name")
    add.add_argument("--blood-group", required=True, help="for example A+ or O-")
    add.add_argument("--antibody-history", action="store_true",
                     help="recipient has formed red-cell antibodies before")
    add.add_argument("--antibody", action="append", default=[],
                     help="known antibody specificity, for example K (repeatable)")
    add_at_argument(add)
    add_notes_argument(add)
    listing = _listing(commands, "list recipients")
    listing.add_argument("--blood-group", default=None)
    listing.add_argument("--antibody-history", action=argparse.BooleanOptionalAction,
                         default=None)
    show = commands.add_parser("show", help="show a recipient and transfusion history")
    show.add_argument("recipient_ref")


def register_transfusion(sub: SubParsers) -> None:
    transfusion = sub.add_parser("transfusion", help="transfusion records for issued units")
    commands = transfusion.add_subparsers(dest="transfusion_command", required=True)
    record = commands.add_parser("record", help="record a transfusion of an issued unit")
    record.add_argument("--unit", required=True, help="issued component unit identifier")
    record.add_argument("--recipient", required=True, help="registered recipient reference")
    add_datetime_argument(record, "--transfused-at")
    record.add_argument("--outcome", default="completed",
                        help="completed, stopped, or adverse_suspected")
    record.add_argument("--volume-ml", type=int, required=True)
    record.add_argument("--id", default=None, help="transfusion identifier (default TXN-<unit>)")
    add_notes_argument(record)
    listing = _listing(commands, "list transfusion records")
    listing.add_argument("--recipient", default=None)
    listing.add_argument("--hospital", default=None)
    listing.add_argument("--outcome", default=None)


def register_trace(sub: SubParsers) -> None:
    trace = sub.add_parser("trace", help="vein-to-vein traceability")
    commands = trace.add_subparsers(dest="trace_command", required=True)
    unit = commands.add_parser("unit", help="trace one unit back to its donor and forward")
    unit.add_argument("unit_id")
    donor = commands.add_parser("donor", help="trace a donor forward to recipients (lookback)")
    donor.add_argument("donor_id")
    donor.add_argument("--limit", type=int, default=1000)


def _add_recipient(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    recipient = Recipient(recipient_ref=args.ref, blood_group=BloodGroup.parse(args.blood_group),
                          registered_at=at_moment(args), registered_by=args.actor,
                          antibody_history=args.antibody_history or bool(args.antibody),
                          known_antibodies=tuple(args.antibody), notes=args.notes)
    created = RecipientStore(store).register_recipient(recipient, actor=args.actor)
    log.info("recipient.registered", recipient_ref=created.recipient_ref, actor=args.actor)
    emit_record(args, "recipient", created, _recipient_line(created), out)
    return 0


def _list_recipients(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    group = BloodGroup.parse(args.blood_group) if args.blood_group else None
    found = RecipientStore(store).list_recipients(
        blood_group=group, antibody_history=args.antibody_history,
        limit=args.limit, offset=args.offset)
    emit_records(args, "recipients", found, _recipient_line, "no recipients found", out=out)
    return 0


def _show_recipient(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    recipients = RecipientStore(store)
    recipient = recipients.get_recipient(args.recipient_ref)
    history = recipients.recipient_history(args.recipient_ref)
    payload = {"recipient": render_values(recipient),
               "transfusions": [render_values(item) for item in history],
               "count": len(history)}
    lines = [_recipient_line(recipient), *(_transfusion_line(item) for item in history)]
    emit(args, payload, "\n".join(lines), out)
    return 0


def _record_transfusion(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = RecipientStore(store).record_transfusion(
        args.unit, args.recipient, actor=args.actor,
        transfused_at=moment_or_now(args.transfused_at, "transfused-at"),
        outcome=TransfusionOutcome.parse(args.outcome), volume_ml=args.volume_ml,
        transfusion_id=args.id, notes=args.notes)
    log.info("transfusion.recorded", transfusion_id=record.transfusion_id,
             unit_id=record.unit_id, outcome=record.outcome.value, actor=args.actor)
    emit_record(args, "transfusion", record, _transfusion_line(record), out)
    return 0 if record.outcome is TransfusionOutcome.COMPLETED else 1


def _list_transfusions(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = TransfusionOutcome.parse(args.outcome) if args.outcome else None
    found = RecipientStore(store).list_transfusions(
        recipient_ref=args.recipient, hospital_id=args.hospital, outcome=outcome,
        limit=args.limit, offset=args.offset)
    emit_records(args, "transfusions", found, _transfusion_line,
                 "no transfusion records found", out=out)
    return 0


def _unit_trace_line(trace: UnitChain) -> str:
    chain = [f"donor {trace.donor_id or '-'}", f"donation {trace.donation_id or '-'}",
             f"components {','.join(trace.donation_components)}",
             f"allocation {trace.allocation_id or '-'}", f"issue {trace.issue_id or '-'}",
             f"hospital {trace.hospital_id or '-'}",
             f"recipient {trace.transfusion.recipient_ref if trace.transfusion else '-'}"]
    unit = trace.unit
    header = f"{unit.unit_id}\t{unit.component_type.value}\t{unit.blood_group.value}"
    return f"{header}\t{unit.status.value}\n" + " -> ".join(chain)


def _trace_unit(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    trace = RecipientStore(store).unit_trace(args.unit_id)
    emit_record(args, "trace", trace, _unit_trace_line(trace), out)
    return 0


def _donor_trace_line(trace: DonorTrace) -> str:
    lines = [f"{entry.donation_id}\t{entry.unit_id}\t{entry.component_type.value}"
             f"\t{entry.status.value}"
             f"\t{entry.transfusion.hospital_id if entry.transfusion else '-'}"
             f"\t{entry.transfusion.recipient_ref if entry.transfusion else '-'}"
             for entry in trace.entries]
    return "\n".join(lines) or f"no units traced for donor {trace.donor_id}"


def _trace_donor(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    trace = RecipientStore(store).donor_trace(args.donor_id, limit=args.limit)
    emit_record(args, "trace", trace, _donor_trace_line(trace), out)
    return 0


_RECIPIENT_HANDLERS = {"add": _add_recipient, "list": _list_recipients, "show": _show_recipient}
_TRANSFUSION_HANDLERS = {"record": _record_transfusion, "list": _list_transfusions}
_TRACE_HANDLERS = {"unit": _trace_unit, "donor": _trace_donor}


Handler = Callable[[argparse.Namespace, Store, TextIO], int]


def _run(handlers: Mapping[str, Handler], command: str, args: argparse.Namespace,
         store: Store, out: TextIO) -> int:
    return handlers[command](args, store, out)


def run_recipient(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _run(_RECIPIENT_HANDLERS, args.recipient_command, args, store, out)


def run_transfusion(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _run(_TRANSFUSION_HANDLERS, args.transfusion_command, args, store, out)


def run_trace(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _run(_TRACE_HANDLERS, args.trace_command, args, store, out)


AREAS = (DbArea("recipient", register_recipient, run_recipient),
         DbArea("transfusion", register_transfusion, run_transfusion),
         DbArea("trace", register_trace, run_trace))
