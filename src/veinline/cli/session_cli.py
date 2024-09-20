"""Collection session commands: plan, open, close, cancel, summarise."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import (
    DATETIME_HELP,
    DbArea,
    SubParsers,
    add_notes_argument,
    add_page_arguments,
    emit,
    emit_record,
    emit_records,
    log,
)
from veinline.records import render_values
from veinline.session_store import (
    SessionSummary,
    create_session,
    get_session,
    list_sessions,
    session_summary,
    transition_session,
)
from veinline.sessions import CollectionSession, SessionStatus
from veinline.store import Store
from veinline.timeutil import parse_date, parse_datetime

_TRANSITION_COMMANDS = {
    "open": SessionStatus.OPEN,
    "close": SessionStatus.CLOSED,
    "cancel": SessionStatus.CANCELLED,
}


def summary_payload(summary: SessionSummary) -> dict[str, object]:
    payload = render_values(summary.session)
    payload.update(
        donations_collected=summary.donations_collected,
        by_status=summary.by_status,
        by_type=summary.by_type,
        places_remaining=summary.capacity.places_remaining,
        is_full=summary.capacity.is_full,
        over_by=summary.capacity.over_by,
    )
    return payload


def _session_line(session: CollectionSession) -> str:
    return (
        f"{session.session_id}\t{session.session_date.isoformat()}\t{session.site_name}"
        f"\t{session.status.value}\tcapacity {session.capacity}"
    )


def register(sub: SubParsers) -> None:
    session = sub.add_parser("session", help="collection session planning")
    session_sub = session.add_subparsers(dest="session_command", required=True)
    session_add = session_sub.add_parser("add", help="plan a collection session")
    session_add.add_argument("--id", required=True, help="unique session identifier")
    session_add.add_argument("--site", required=True, help="site name")
    session_add.add_argument("--date", required=True, help="session date, YYYY-MM-DD")
    session_add.add_argument("--starts-at", required=True, help=DATETIME_HELP)
    session_add.add_argument("--ends-at", required=True, help=DATETIME_HELP)
    session_add.add_argument("--capacity", type=int, required=True, help="donor places, 1..500")
    session_add.add_argument("--lead", required=True, help="actor leading the session")
    add_notes_argument(session_add)
    session_listing = session_sub.add_parser("list", help="list collection sessions")
    status_help = "planned, open, closed, or cancelled"
    session_listing.add_argument("--status", default=None, help=status_help)
    session_listing.add_argument("--site", default=None)
    for flag, dest, bound in (("--from", "date_from", "earliest"), ("--to", "date_to", "latest")):
        bound_help = f"{bound} date, YYYY-MM-DD"
        session_listing.add_argument(flag, dest=dest, default=None, help=bound_help)
    add_page_arguments(session_listing)
    for name in ("show", "summary", *_TRANSITION_COMMANDS):
        session_parser = session_sub.add_parser(name, help=f"{name} a collection session")
        session_parser.add_argument("session_id")


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    command: str = args.session_command
    if command == "add":
        session = CollectionSession(
            args.id,
            args.site,
            parse_date(args.date, "date"),
            parse_datetime(args.starts_at, "starts-at"),
            parse_datetime(args.ends_at, "ends-at"),
            args.capacity,
            args.lead,
            notes=args.notes,
        )
        planned = create_session(store, session, actor=args.actor)
        log.info("session.planned", session_id=planned.session_id, actor=args.actor)
        emit_record(args, "session", planned, _session_line(planned), out)
        return 0
    if command == "list":
        status = SessionStatus.parse(args.status) if args.status else None
        date_from = parse_date(args.date_from, "from") if args.date_from else None
        date_to = parse_date(args.date_to, "to") if args.date_to else None
        sessions = list_sessions(
            store, status, args.site, date_from, date_to, limit=args.limit, offset=args.offset
        )
        emit_records(args, "sessions", sessions, _session_line, "no sessions found", out=out)
        return 0
    if command == "show":
        found = get_session(store, args.session_id)
        emit_record(args, "session", found, _session_line(found), out)
        return 0
    if command == "summary":
        summary = session_summary(store, args.session_id)
        text = (
            f"{_session_line(summary.session)}\tcollected {summary.donations_collected}"
            f"\tplaces remaining {summary.capacity.places_remaining}"
        )
        emit(args, {"summary": summary_payload(summary)}, text, out)
        return 0
    moved = transition_session(
        store, args.session_id, _TRANSITION_COMMANDS[command], actor=args.actor
    )
    payload: dict[str, object] = {"session": render_values(moved)}
    if command == "close":
        payload["summary"] = summary_payload(session_summary(store, moved.session_id))
    emit(args, payload, _session_line(moved), out)
    return 0


AREA = DbArea("session", register, run)
