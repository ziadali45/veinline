"""Quality commands: nonconformances, CAPA, documents, overdue chase.

Overdue is a partial answer, not a failure of the question: the
report prints in full and exits 1 while anything is late, so a
scheduled check can alert on the exit code alone. Closure refused
by the CAPA rules is likewise exit 1; unusable input is exit 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_datetime_argument,
    add_page_arguments,
    at_moment,
    emit,
    emit_record,
    emit_records,
    log,
    moment_or_now,
)
from veinline.quality import (
    CapaAction,
    DocumentRecord,
    Nonconformance,
    NonconformanceSeverity,
    NonconformanceStatus,
    QualityArea,
)
from veinline.quality_store import QualityStore
from veinline.records import render_values
from veinline.store import Store


def _nc_line(record: Nonconformance) -> str:
    link = f"\t{record.linked_entity_type}:{record.linked_entity_id}" \
        if record.linked_entity_id else ""
    return (f"{record.nonconformance_id}\t{record.area.value}\t{record.severity.value}"
            f"\t{record.status.value}\t{record.description}{link}")


def _capa_line(action: CapaAction) -> str:
    return (f"{action.capa_id}\t{action.nonconformance_id}\t{action.kind.value}"
            f"\t{action.status.value}\tdue {action.due_date.isoformat()}\t{action.owner}"
            f"\t{action.description}")


def _document_line(document: DocumentRecord) -> str:
    effective = document.effective_date.isoformat() if document.effective_date else "-"
    return (f"{document.document_id}\tv{document.version}\t{document.status.value}"
            f"\teffective {effective}\treview due {document.review_due_date.isoformat()}"
            f"\t{document.title}")


def _emit_nc(args: argparse.Namespace, record: Nonconformance, out: TextIO) -> int:
    emit_record(args, "nonconformance", record, _nc_line(record), out)
    return 0


def register(sub: SubParsers) -> None:
    quality = sub.add_parser("quality", help="nonconformances, CAPA, controlled documents")
    commands = quality.add_subparsers(dest="quality_command", required=True)
    raise_cmd = commands.add_parser("raise", help="report a nonconformance")
    raise_cmd.add_argument("--id", required=True, help="unique nonconformance identifier")
    raise_cmd.add_argument("--area", required=True,
                           help="collection, testing, inventory, dispatch, clinical, other")
    raise_cmd.add_argument("--severity", required=True, help="minor, major, or critical")
    raise_cmd.add_argument("--description", required=True, help="what did not go as planned")
    raise_cmd.add_argument("--reported-by", default="", help="reporter (default: the actor)")
    add_datetime_argument(raise_cmd, "--reported-at")
    raise_cmd.add_argument("--linked-type", default=None, help="linked entity type, e.g. donation")
    raise_cmd.add_argument("--linked-id", default=None, help="linked entity identifier")
    raise_cmd.add_argument("--root-cause", default="", help="root cause, if already known")
    listing = commands.add_parser("list", help="list nonconformances")
    listing.add_argument("--area", default=None)
    listing.add_argument("--severity", default=None)
    listing.add_argument("--status", default=None,
                         help="open, under_investigation, capa_planned, or closed")
    add_page_arguments(listing)
    show = commands.add_parser("show", help="show one nonconformance and its CAPA actions")
    show.add_argument("nonconformance_id")
    investigate = commands.add_parser("investigate", help="open the investigation")
    investigate.add_argument("nonconformance_id")
    investigate.add_argument("--root-cause", default="", help="root cause found so far")
    close = commands.add_parser("close", help="close once every CAPA action is verified")
    close.add_argument("nonconformance_id")
    close.add_argument("--root-cause", default="", help="final root cause, if not yet recorded")
    add_at_argument(close)


def _raise(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = Nonconformance(
        args.id, QualityArea.parse(args.area), NonconformanceSeverity.parse(args.severity),
        args.description, moment_or_now(args.reported_at, "reported-at"),
        args.reported_by or args.actor, root_cause=args.root_cause,
        linked_entity_type=args.linked_type, linked_entity_id=args.linked_id)
    raised = QualityStore(store).raise_nonconformance(record, actor=args.actor)
    log.info("quality.raised", nonconformance_id=raised.nonconformance_id, actor=args.actor)
    return _emit_nc(args, raised, out)


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    records = QualityStore(store).list_nonconformances(
        area=QualityArea.parse(args.area) if args.area else None,
        severity=NonconformanceSeverity.parse(args.severity) if args.severity else None,
        status=NonconformanceStatus.parse(args.status) if args.status else None,
        limit=args.limit, offset=args.offset)
    emit_records(args, "nonconformances", records, _nc_line, "no nonconformances found", out=out)
    return 0


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    quality = QualityStore(store)
    record = quality.get_nonconformance(args.nonconformance_id)
    actions = quality.capa_actions_for(args.nonconformance_id)
    payload: dict[str, object] = {"nonconformance": render_values(record),
                                  "capa_actions": [render_values(action) for action in actions]}
    text = "\n".join([_nc_line(record), *(_capa_line(action) for action in actions)])
    emit(args, payload, text, out)
    return 0


def _investigate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = QualityStore(store).investigate_nonconformance(
        args.nonconformance_id, actor=args.actor, root_cause=args.root_cause)
    return _emit_nc(args, record, out)


def _close(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = QualityStore(store).close_nonconformance(
        args.nonconformance_id, actor=args.actor, at=at_moment(args),
        root_cause=args.root_cause)
    return _emit_nc(args, record, out)


_HANDLERS = {"raise": _raise, "list": _list, "show": _show,
             "investigate": _investigate, "close": _close}


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _HANDLERS[args.quality_command](args, store, out)


AREA = DbArea("quality", register, run)
