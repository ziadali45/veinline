"""Collection session commands: plan, open, close, cancel, summarise."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import emit, log, require_store
from veinline.cli.shared import DATETIME_HELP, add_page_arguments, emit_listing
from veinline.repository import render_values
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

COMMAND = "session"
NEEDS_DB = True

_TRANSITION_COMMANDS = {
    "open": SessionStatus.OPEN,
    "close": SessionStatus.CLOSED,
    "cancel": SessionStatus.CANCELLED,
}


def session_payload(session: CollectionSession) -> dict[str, object]:
    return render_values(session)


def summary_payload(summary: SessionSummary) -> dict[str, object]:
    payload = session_payload(summary.session)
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


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    session = sub.add_parser(COMMAND, help="collection session planning")
    session_sub = session.add_subparsers(dest="session_command", required=True)
    add = session_sub.add_parser("add", help="plan a collection session")
    add.add_argument("--id", required=True, help="unique session identifier")
    add.add_argument("--site", required=True, help="site name")
    add.add_argument("--date", required=True, help="session date, YYYY-MM-DD")
    add.add_argument("--starts-at", required=True, help=DATETIME_HELP)
    add.add_argument("--ends-at", required=True, help=DATETIME_HELP)
    add.add_argument("--capacity", type=int, required=True, help="donor places, 1..500")
    add.add_argument("--lead", required=True, help="actor leading the session")
    add.add_argument("--notes", default="")
    listing = session_sub.add_parser("list", help="list collection sessions")
    listing.add_argument("--status", default=None, help="planned, open, closed, or cancelled")
    listing.add_argument("--site", default=None)
    listing.add_argument("--from", dest="date_from", default=None, help="earliest date, YYYY-MM-DD")
    listing.add_argument("--to", dest="date_to", default=None, help="latest date, YYYY-MM-DD")
    add_page_arguments(listing)
    for name in ("show", "summary", *_TRANSITION_COMMANDS):
        parser = session_sub.add_parser(name, help=f"{name} a collection session")
        parser.add_argument("session_id")


def run(args: argparse.Namespace, store_or_none: Store | None, out: TextIO) -> int:
    store = require_store(store_or_none)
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
        emit(args, {"session": session_payload(planned)}, _session_line(planned), out)
        return 0
    if command == "list":
        status = SessionStatus.parse(args.status) if args.status else None
        date_from = parse_date(args.date_from, "from") if args.date_from else None
        date_to = parse_date(args.date_to, "to") if args.date_to else None
        sessions = list_sessions(
            store, status, args.site, date_from, date_to, limit=args.limit, offset=args.offset
        )
        entries = [session_payload(item) for item in sessions]
        lines = [_session_line(item) for item in sessions]
        emit_listing(args, "sessions", entries, lines, "no sessions found", out=out)
        return 0
    if command == "show":
        found = get_session(store, args.session_id)
        emit(args, {"session": session_payload(found)}, _session_line(found), out)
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
    payload: dict[str, object] = {"session": session_payload(moved)}
    if command == "close":
        payload["summary"] = summary_payload(session_summary(store, moved.session_id))
    emit(args, payload, _session_line(moved), out)
    return 0
