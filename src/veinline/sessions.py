"""Collection sessions: scheduled donation drives at a site.

A session moves planned -> open -> closed, and may be cancelled from
planned or open. Closed and cancelled are terminal. Overlap and
capacity arithmetic are pure functions so the repository and CLI share
exactly one definition of both rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

from veinline.failures import block, reject
from veinline.timeutil import require_ordered
from veinline.validation import parse_enum, require_identifier, require_int_range, require_text

MIN_SESSION_CAPACITY = 1
MAX_SESSION_CAPACITY = 500


class SessionStatus(Enum):
    PLANNED = "planned"
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"

    @classmethod
    def parse(cls, text: str) -> SessionStatus:
        return parse_enum(cls, text, field="session_status")

    @property
    def is_terminal(self) -> bool:
        return self in (SessionStatus.CLOSED, SessionStatus.CANCELLED)

    @property
    def blocks_site(self) -> bool:
        """Planned/open sessions reserve their site; terminal ones do not."""
        return self in (SessionStatus.PLANNED, SessionStatus.OPEN)


SESSION_TRANSITIONS: dict[SessionStatus, frozenset[SessionStatus]] = {
    SessionStatus.PLANNED: frozenset({SessionStatus.OPEN, SessionStatus.CANCELLED}),
    SessionStatus.OPEN: frozenset({SessionStatus.CLOSED, SessionStatus.CANCELLED}),
    SessionStatus.CLOSED: frozenset(),
    SessionStatus.CANCELLED: frozenset(),
}


@dataclass(frozen=True)
class CollectionSession:
    session_id: str
    site_name: str
    session_date: date
    starts_at: datetime
    ends_at: datetime
    capacity: int
    lead_actor: str
    status: SessionStatus = SessionStatus.PLANNED
    notes: str = ""


def validate_session(session: CollectionSession) -> CollectionSession:
    """Return a normalised session, refusing anything inconsistent."""
    session_id = require_identifier(session.session_id, "session_id")
    site_name = require_text(session.site_name, "site_name")
    lead_actor = require_text(session.lead_actor, "lead_actor")
    require_int_range(
        session.capacity, "capacity", minimum=MIN_SESSION_CAPACITY, maximum=MAX_SESSION_CAPACITY
    )
    if session.starts_at.tzinfo is None or session.ends_at.tzinfo is None:
        reject("session times must carry a timezone", "naive_datetime")
    require_ordered(
        session.starts_at, session.ends_at, start_field="starts_at", end_field="ends_at"
    )
    # The session date is the UTC calendar date the drive starts; a
    # mismatch would put donations on a different day than the roster.
    if session.session_date != session.starts_at.date():
        reject(
            f"session_date {session.session_date} != starts_at date {session.starts_at.date()}",
            "session_date_mismatch",
        )
    return CollectionSession(
        session_id,
        site_name,
        session.session_date,
        session.starts_at,
        session.ends_at,
        session.capacity,
        lead_actor,
        session.status,
        session.notes.strip(),
    )


def ensure_session_transition(current: SessionStatus, target: SessionStatus) -> None:
    if target not in SESSION_TRANSITIONS[current]:
        block(
            f"session cannot move from {current.value} to {target.value}",
            "invalid_session_transition",
        )


def sessions_overlap(first: CollectionSession, second: CollectionSession) -> bool:
    """True when two sessions claim the same site at overlapping times.

    Site names compare case-insensitively after stripping. Sessions
    that merely touch (one ends as the other starts) do not overlap,
    so back-to-back drives at one site are allowed.
    """
    if first.site_name.strip().lower() != second.site_name.strip().lower():
        return False
    return first.starts_at < second.ends_at and second.starts_at < first.ends_at


def conflicting_sessions(
    candidate: CollectionSession, existing: tuple[CollectionSession, ...]
) -> tuple[CollectionSession, ...]:
    """Active sessions at the candidate's site that clash with it."""
    return tuple(
        other
        for other in existing
        if other.session_id != candidate.session_id
        and other.status.blocks_site
        and sessions_overlap(candidate, other)
    )


@dataclass(frozen=True)
class CapacityState:
    capacity: int
    collected: int
    places_remaining: int
    is_full: bool
    over_by: int


def capacity_state(session: CollectionSession, collected: int) -> CapacityState:
    """Capacity arithmetic for a session given its donation count."""
    if collected < 0:
        reject("collected count cannot be negative", "negative_count")
    return CapacityState(
        capacity=session.capacity,
        collected=collected,
        places_remaining=max(session.capacity - collected, 0),
        is_full=collected >= session.capacity,
        over_by=max(collected - session.capacity, 0),
    )
