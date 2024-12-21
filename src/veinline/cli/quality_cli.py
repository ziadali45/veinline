"""Quality commands: nonconformances, CAPA, documents, overdue chase.

Overdue is a partial answer, not a failure of the question: the
report prints in full and exits 1 while anything is late, so a
scheduled check can alert on the exit code alone. Closure refused
by the CAPA rules is likewise exit 1; unusable input is exit 2.
"""

from __future__ import annotations

import argparse
from datetime import date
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
    CapaKind,
    CapaStatus,
    DocumentRecord,
    DocumentStatus,
    Nonconformance,
    NonconformanceSeverity,
    NonconformanceStatus,
    QualityArea,
)
from veinline.quality_store import QualityStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_date_or_none, utc_now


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


def _register_reports(commands: SubParsers) -> None:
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


def _register_actions_and_documents(commands: SubParsers) -> None:
    capa_add = commands.add_parser("capa-add", help="plan a corrective/preventive action")
    capa_add.add_argument("--id", required=True, help="unique CAPA identifier")
    capa_add.add_argument("--nonconformance", required=True, help="nonconformance it answers")
    capa_add.add_argument("--kind", required=True, help="corrective or preventive")
    capa_add.add_argument("--description", required=True, help="what will be done")
    capa_add.add_argument("--owner", required=True, help="who owns the action")
    capa_add.add_argument("--due", required=True, help="due date, YYYY-MM-DD")
    progress = commands.add_parser("capa-progress", help="move a CAPA action forward")
    progress.add_argument("capa_id")
    progress.add_argument("--status", required=True, help="in_progress or done")
    add_at_argument(progress)
    verify = commands.add_parser("capa-verify", help="verify a done CAPA action effective")
    verify.add_argument("capa_id")
    verify.add_argument("--effectiveness", required=True, help="how effectiveness was checked")
    add_at_argument(verify)
    doc_add = commands.add_parser("document-add", help="register a controlled document")
    doc_add.add_argument("--id", required=True, help="unique document identifier")
    doc_add.add_argument("--title", required=True)
    doc_add.add_argument("--version", required=True, help="dotted version, e.g. 2.1")
    doc_add.add_argument("--effective", default=None, help="effective date, YYYY-MM-DD")
    doc_add.add_argument("--review-due", required=True, help="review due date, YYYY-MM-DD")
    doc_add.add_argument("--status", default="effective", help="draft or effective")
    supersede = commands.add_parser("document-supersede", help="replace a document version")
    supersede.add_argument("document_id", help="effective version being replaced")
    supersede.add_argument("--id", required=True, help="new version identifier")
    supersede.add_argument("--title", default="", help="title (default: the replaced title)")
    supersede.add_argument("--version", required=True, help="dotted version, e.g. 3.0")
    supersede.add_argument("--effective", required=True, help="effective date, YYYY-MM-DD")
    supersede.add_argument("--review-due", required=True, help="review due date, YYYY-MM-DD")
    documents = commands.add_parser("documents", help="list controlled documents")
    documents.add_argument("--status", default=None, help="draft, effective, or superseded")
    add_page_arguments(documents)
    overdue = commands.add_parser("overdue", help="CAPA and document reviews past due")
    overdue.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default: today)")
    summary = commands.add_parser("summary", help="quality counts by area, severity, status")
    summary.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default: today)")


def register(sub: SubParsers) -> None:
    quality = sub.add_parser("quality", help="nonconformances, CAPA, controlled documents")
    commands = quality.add_subparsers(dest="quality_command", required=True)
    _register_reports(commands)
    _register_actions_and_documents(commands)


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


def _capa_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    action = CapaAction(args.id, args.nonconformance, CapaKind.parse(args.kind),
                        args.description, args.owner, parse_date(args.due, "due"))
    added = QualityStore(store).add_capa_action(action, actor=args.actor)
    emit_record(args, "capa_action", added, _capa_line(added), out)
    return 0


def _capa_progress(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    moved = QualityStore(store).progress_capa_action(
        args.capa_id, CapaStatus.parse(args.status), actor=args.actor, at=at_moment(args))
    emit_record(args, "capa_action", moved, _capa_line(moved), out)
    return 0


def _capa_verify(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    verified = QualityStore(store).verify_capa_action(
        args.capa_id, actor=args.actor, at=at_moment(args),
        effectiveness_check=args.effectiveness)
    emit_record(args, "capa_action", verified, _capa_line(verified), out)
    return 0


def _document_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    document = DocumentRecord(
        args.id, args.title, args.version, parse_date(args.review_due, "review-due"),
        status=DocumentStatus.parse(args.status),
        effective_date=parse_date_or_none(args.effective, "effective"))
    added = QualityStore(store).register_document(document, actor=args.actor)
    emit_record(args, "document", added, _document_line(added), out)
    return 0


def _document_supersede(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    quality = QualityStore(store)
    title = args.title or quality.get_document(args.document_id).title
    replacement = DocumentRecord(
        args.id, title, args.version, parse_date(args.review_due, "review-due"),
        effective_date=parse_date(args.effective, "effective"))
    superseding = quality.supersede_document(args.document_id, replacement, actor=args.actor)
    emit_record(args, "document", superseding, _document_line(superseding), out)
    return 0


def _documents(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = QualityStore(store).list_documents(
        status=DocumentStatus.parse(args.status) if args.status else None,
        limit=args.limit, offset=args.offset)
    emit_records(args, "documents", listed, _document_line, "no documents found", out=out)
    return 0


def _on_date(args: argparse.Namespace) -> date:
    """The ``--on`` as-of date of a report, defaulting to today (UTC)."""
    return parse_date_or_none(args.on, "on") or utc_now().date()


def _overdue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = _on_date(args)
    report = QualityStore(store).overdue_report(on)
    payload: dict[str, object] = {
        "on": on.isoformat(), "count": report.total,
        "capa_actions": [render_values(action, days_overdue=action.days_overdue(on))
                         for action in report.capa_actions],
        "documents": [render_values(document, days_overdue=document.days_review_overdue(on))
                      for document in report.documents]}
    lines = [f"overdue CAPA\t{_capa_line(action)}\t{action.days_overdue(on)} days"
             for action in report.capa_actions]
    lines += [f"overdue review\t{_document_line(document)}"
              f"\t{document.days_review_overdue(on)} days" for document in report.documents]
    emit(args, payload, "\n".join(lines) or f"nothing overdue on {on.isoformat()}", out)
    return 1 if report.total else 0


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = _on_date(args)
    summary = QualityStore(store).quality_summary(on)
    payload: dict[str, object] = {"on": on.isoformat(), "summary": render_values(summary)}

    def counts(label: str, values: dict[str, int]) -> str:
        return f"{label}: " + ", ".join(f"{name} {count}" for name, count in values.items())

    text = "\n".join([
        counts("by area", summary.by_area), counts("by severity", summary.by_severity),
        counts("by status", summary.by_status),
        f"unverified CAPA {summary.unverified_capa} (overdue {summary.overdue_capa})",
        f"effective documents {summary.effective_documents}"
        f" (review overdue {summary.overdue_document_reviews})"])
    emit(args, payload, text, out)
    return 0


_HANDLERS = {"raise": _raise, "list": _list, "show": _show,
             "investigate": _investigate, "close": _close, "capa-add": _capa_add,
             "capa-progress": _capa_progress, "capa-verify": _capa_verify,
             "document-add": _document_add, "document-supersede": _document_supersede,
             "documents": _documents, "overdue": _overdue, "summary": _summary}


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _HANDLERS[args.quality_command](args, store, out)


AREA = DbArea("quality", register, run)
