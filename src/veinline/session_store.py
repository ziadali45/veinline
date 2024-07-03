"""Persistence for collection sessions."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from veinline.failures import block
from veinline.repository import (
    audit,
    chosen,
    fetch,
    insert,
    mutation,
    page,
    render_values,
    require_new,
    sum_by,
    update,
)
from veinline.sessions import (
    CapacityState,
    CollectionSession,
    SessionStatus,
    capacity_state,
    conflicting_sessions,
    ensure_session_transition,
    validate_session,
)
from veinline.store import Store
from veinline.timeutil import stored_datetime


def _session_from_row(row: sqlite3.Row) -> CollectionSession:
    return CollectionSession(
        str(row["session_id"]),
        str(row["site_name"]),
        date.fromisoformat(str(row["session_date"])),
        stored_datetime(str(row["starts_at"])),
        stored_datetime(str(row["ends_at"])),
        int(row["capacity"]),
        str(row["lead_actor"]),
        SessionStatus.parse(str(row["status"])),
        str(row["notes"]),
    )


def get_session(store: Store, session_id: str) -> CollectionSession:
    row = fetch(store, "collection_sessions", session_id, "session_not_found")
    return _session_from_row(row)


@mutation
def create_session(store: Store, session: CollectionSession, *, actor: str) -> CollectionSession:
    """Plan a session, refusing a site clash with an active session."""
    planned = validate_session(session)
    if planned.status is not SessionStatus.PLANNED:
        block("a new session starts planned; open it explicitly", "session_must_start_planned")
    require_new(store, "collection_sessions", planned.session_id, "duplicate_session")
    rows = store.query(
        "SELECT * FROM collection_sessions WHERE lower(site_name) = lower(?)"
        " AND status IN ('planned', 'open')",
        (planned.site_name,),
    )
    clashes = conflicting_sessions(planned, tuple(_session_from_row(r) for r in rows))
    if clashes:
        block(
            f"site {planned.site_name} already hosts session {clashes[0].session_id} then",
            "session_overlap",
        )
    insert(
        store,
        "collection_sessions",
        render_values(planned, storage=True),
    )
    audit(store, actor, "session.create", planned.session_id, planned.site_name)
    return planned


def list_sessions(
    store: Store,
    status: SessionStatus | None = None,
    site_name: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    *,
    limit: int = 100,
    offset: int = 0,
) -> tuple[CollectionSession, ...]:
    candidates: list[tuple[str, object]] = [
        ("status = ?", status.value if status else None),
        ("lower(site_name) = lower(?)", site_name),
        ("session_date >= ?", date_from.isoformat() if date_from else None),
        ("session_date <= ?", date_to.isoformat() if date_to else None),
    ]
    session_rows = page(
        store,
        "collection_sessions",
        chosen(candidates),
        "session_date, starts_at, session_id",
        (limit, offset),
    )
    return tuple(map(_session_from_row, session_rows))


def donation_count(store: Store, session_id: str) -> int:
    counted = store.scalar("SELECT COUNT(*) FROM donations WHERE session_id = ?", (session_id,))
    return int(str(counted))


@mutation
def transition_session(
    store: Store, session_id: str, target: SessionStatus, *, actor: str
) -> CollectionSession:
    """Open, close, or cancel a session under the transition guard.

    Cancelling a session that already collected donations is a
    conflict: those units exist and the session record is their
    provenance. Closing records the final collected count against
    capacity in the audit detail.
    """
    current = get_session(store, session_id)
    ensure_session_transition(current.status, target)
    collected = donation_count(store, session_id)
    if target is SessionStatus.CANCELLED and collected:
        block(
            f"session {session_id} has {collected} donations; cannot cancel",
            "session_has_donations",
        )
    update(store, "collection_sessions", session_id, {"status": target.value})
    detail = f"{current.status.value}->{target.value}"
    if target is SessionStatus.CLOSED:
        detail += f" collected={collected} capacity={current.capacity}"
    audit(store, actor, f"session.{target.value}", session_id, detail)
    return get_session(store, session_id)


@dataclass(frozen=True)
class SessionSummary:
    session: CollectionSession
    donations_collected: int
    by_status: dict[str, int]
    by_type: dict[str, int]
    capacity: CapacityState


def session_summary(store: Store, session_id: str) -> SessionSummary:
    session = get_session(store, session_id)
    grouped = store.query(
        "SELECT status, donation_type, COUNT(*) AS n FROM donations"
        " WHERE session_id = ? GROUP BY status, donation_type",
        (session_id,),
    )
    by_status = sum_by(grouped, "status")
    by_type = sum_by(grouped, "donation_type")
    collected = sum(by_status.values())
    return SessionSummary(
        session, collected, by_status, by_type, capacity_state(session, collected)
    )
