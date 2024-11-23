"""Haemovigilance commands: report, investigate, conclude, recall."""

from __future__ import annotations

import argparse
from typing import TextIO, TypeVar

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_datetime_argument,
    add_page_arguments,
    at_moment,
    emit,
    emit_listing,
    log,
)
from veinline.haemovigilance import (
    AdverseEvent,
    AdverseReactionType,
    EventOutcome,
    Imputability,
    InvestigationStatus,
    OnsetTiming,
    recall_decision,
)
from veinline.haemovigilance_store import HaemovigilanceStore, RecallReport
from veinline.reactions import ReactionSeverity
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_datetime
from veinline.validation import ParseableEnum

EnumT = TypeVar("EnumT", bound=ParseableEnum)


def _optional(enum_type: type[EnumT], text: str | None) -> EnumT | None:
    """Parse an optional enum flag; absent stays absent."""
    return enum_type.parse(text) if text else None


def event_payload(event: AdverseEvent) -> dict[str, object]:
    decision = recall_decision(event)
    return render_values(event, recall_required=decision.required,
                         recall_reason=decision.reason)


def _event_line(event: AdverseEvent) -> str:
    return (f"{event.event_id}\t{event.unit_id}\t{event.hospital_id}"
            f"\t{event.reaction_type.value}\t{event.severity.value}"
            f"\t{event.imputability.value}\t{event.status.value}")


def _emit_event(args: argparse.Namespace, event: AdverseEvent, out: TextIO) -> None:
    emit(args, {"event": event_payload(event)}, _event_line(event), out)


def _recall_payload(report: RecallReport) -> dict[str, object]:
    return {
        "event_id": report.event.event_id,
        "recall_required": report.decision.required,
        "recall_reason": report.decision.reason,
        "recall": render_values(report.recall) if report.recall else None,
        "quarantined": [render_values(unit) for unit in report.quarantined],
        "already_quarantined": list(report.already_quarantined),
        "issued_siblings": [render_values(sibling) for sibling in report.issued_siblings],
        "affected_order_ids": list(report.affected_order_ids),
        "affected_hospital_ids": list(report.affected_hospital_ids),
    }


def _recall_text(report: RecallReport) -> str:
    if not report.decision.required:
        return f"no recall for {report.event.event_id}: {report.decision.reason}"
    recall_id = report.recall.recall_id if report.recall else ""
    lines = [f"recall {recall_id} for {report.event.event_id}: {report.decision.reason}"]
    lines += [f"quarantined\t{unit.unit_id}\twas {unit.previous_status}"
              for unit in report.quarantined]
    lines += [f"already quarantined\t{unit_id}" for unit_id in report.already_quarantined]
    lines += [f"issued sibling\t{s.unit_id}\torder {s.order_id}\thospital {s.hospital_id}"
              for s in report.issued_siblings]
    if report.affected_order_ids:
        lines.append("affected orders: " + ", ".join(report.affected_order_ids))
    if report.affected_hospital_ids:
        lines.append("affected hospitals: " + ", ".join(report.affected_hospital_ids))
    return "\n".join(lines)


def register(sub: SubParsers) -> None:
    vigilance = sub.add_parser("vigilance", help="adverse transfusion reactions and recall")
    vigilance_sub = vigilance.add_subparsers(dest="vigilance_command", required=True)
    report = vigilance_sub.add_parser("report", help="report a reaction against an issued unit")
    report.add_argument("--id", required=True, help="unique adverse event identifier")
    report.add_argument("--unit", required=True, help="issued unit identifier")
    report.add_argument("--hospital", required=True, help="reporting hospital identifier")
    add_datetime_argument(report, "--reported-at", required=True)
    report.add_argument("--onset", required=True, help="immediate or delayed")
    report.add_argument("--type", required=True,
                        help="febrile, allergic, haemolytic, trali, taco, bacterial, or other")
    report.add_argument("--severity", required=True, help="mild, moderate, or severe")
    report.add_argument("--imputability", required=True,
                        help="definite, probable, possible, unlikely, or excluded")
    report.add_argument("--outcome", required=True,
                        help="recovered, recovering, sequelae, fatal, or unknown")
    report.add_argument("--description", required=True)
    events_listing = vigilance_sub.add_parser("list", help="list adverse events")
    events_listing.add_argument("--status", default=None,
                                help="reported, under_investigation, or concluded")
    events_listing.add_argument("--hospital", default=None)
    events_listing.add_argument("--unit", default=None)
    events_listing.add_argument("--type", default=None)
    events_listing.add_argument("--imputability", default=None)
    add_page_arguments(events_listing)
    show = vigilance_sub.add_parser("show", help="show one adverse event and its recall")
    show.add_argument("event_id")
    investigate = vigilance_sub.add_parser("investigate", help="open the investigation")
    investigate.add_argument("event_id")
    investigate.add_argument("--notes", default="", help="interim investigation notes")
    conclude = vigilance_sub.add_parser("conclude", help="conclude with findings")
    conclude.add_argument("event_id")
    conclude.add_argument("--findings", required=True)
    conclude.add_argument("--imputability", default=None, help="final imputability, if revised")
    conclude.add_argument("--outcome", default=None, help="final outcome, if revised")
    add_at_argument(conclude)
    recall = vigilance_sub.add_parser("recall", help="recall sibling units from the donation")
    recall.add_argument("event_id")
    recall.add_argument("--id", default=None, help="recall identifier (default REC-<event>)")
    add_at_argument(recall)


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    vigilance = HaemovigilanceStore(store)
    if args.vigilance_command == "report":
        event = AdverseEvent(
            args.id, args.unit, args.hospital,
            parse_datetime(args.reported_at, "reported-at"), OnsetTiming.parse(args.onset),
            AdverseReactionType.parse(args.type), ReactionSeverity.parse(args.severity),
            Imputability.parse(args.imputability), EventOutcome.parse(args.outcome),
            args.description)
        recorded = vigilance.report_event(event, actor=args.actor)
        log.info("vigilance.reported", event_id=recorded.event_id, actor=args.actor)
        _emit_event(args, recorded, out)
        return 0
    if args.vigilance_command == "list":
        listed = vigilance.list_events(
            status=_optional(InvestigationStatus, args.status), hospital_id=args.hospital,
            unit_id=args.unit, reaction_type=_optional(AdverseReactionType, args.type),
            imputability=_optional(Imputability, args.imputability),
            limit=args.limit, offset=args.offset)
        emit_listing(args, "events", [event_payload(item) for item in listed],
                     [_event_line(item) for item in listed], "no adverse events found", out=out)
        return 0
    if args.vigilance_command == "show":
        event = vigilance.get_event(args.event_id)
        stored = vigilance.find_recall(args.event_id)
        payload = event_payload(event)
        payload["recall"] = render_values(stored[0]) if stored else None
        payload["recalled_units"] = [render_values(unit) for unit in stored[1]] if stored else []
        text = _event_line(event)
        if stored:
            text += f"\nrecall {stored[0].recall_id}: {len(stored[1])} units quarantined"
        emit(args, {"event": payload}, text, out)
        return 0
    if args.vigilance_command == "investigate":
        _emit_event(args, vigilance.investigate_event(
            args.event_id, actor=args.actor, notes=args.notes), out)
        return 0
    if args.vigilance_command == "conclude":
        final_event = vigilance.conclude_event(
            args.event_id, findings=args.findings, actor=args.actor,
            imputability=_optional(Imputability, args.imputability),
            outcome=_optional(EventOutcome, args.outcome), at=at_moment(args))
        _emit_event(args, final_event, out)
        return 0
    # recall: finding siblings in stock (or already issued elsewhere)
    # is a partial/negative answer, exit 1 with the full payload.
    report = vigilance.recall_siblings(
        args.event_id, actor=args.actor, recall_id=args.id, at=at_moment(args))
    emit(args, {"recall_report": _recall_payload(report)}, _recall_text(report), out)
    return 1 if report.quarantined or report.issued_siblings else 0


AREA = DbArea("vigilance", register, run)
