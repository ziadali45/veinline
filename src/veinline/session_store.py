"""Persistence for collection sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository, chosen, page_records, sum_by
from veinline.sessions import (
    CapacityState,
    CollectionSession,
    SessionStatus,
    capacity_state,
    conflicting_sessions,
    ensure_session_transition,
    validate_session,
)


@dataclass(frozen=True)
class SessionSummary:
    session: CollectionSession
    donations_collected: int
    by_status: dict[str, int]
    by_type: dict[str, int]
    capacity: CapacityState


class SessionStore(Repository):
    """Collection sessions over a shared store; one transaction per mutation."""

    def get_session(self, session_id: str) -> CollectionSession:
        return self._get("collection_sessions", session_id, "session_not_found", CollectionSession)

    def create_session(self, session: CollectionSession, *, actor: str) -> CollectionSession:
        """Plan a session, refusing a site clash with an active session."""
        with self._write(actor) as creator:
            planned = validate_session(session)
            if planned.status is not SessionStatus.PLANNED:
                block(
                    "a new session starts planned; open it explicitly", "session_must_start_planned"
                )
            self._require_new("collection_sessions", planned.session_id, "duplicate_session")
            active_at_site = self._query(
                "SELECT * FROM collection_sessions WHERE lower(site_name) = lower(?)"
                " AND status IN ('planned', 'open')",
                (planned.site_name,),
            )
            clashes = conflicting_sessions(
                planned, tuple(from_row(CollectionSession, row) for row in active_at_site)
            )
            if clashes:
                block(
                    f"site {planned.site_name} already hosts session {clashes[0].session_id} then",
                    "session_overlap",
                )
            self._insert("collection_sessions", planned)
            self._audit(creator, "session.create", "session", planned.session_id, planned.site_name)
        return planned

    def list_sessions(
        self,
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
        return page_records(
            self._store,
            "collection_sessions",
            chosen(candidates),
            "session_date, starts_at, session_id",
            (limit, offset),
            record_type=CollectionSession,
        )

    def donation_count(self, session_id: str) -> int:
        return self._count("SELECT COUNT(*) FROM donations WHERE session_id = ?", (session_id,))

    def transition_session(
        self, session_id: str, target: SessionStatus, *, actor: str
    ) -> CollectionSession:
        """Open, close, or cancel a session under the transition guard.

        Cancelling a session that already collected donations is a
        conflict: those units exist and the session record is their
        provenance. Closing records the final collected count against
        capacity in the audit detail.
        """
        with self._write(actor) as changer:
            current = self.get_session(session_id)
            ensure_session_transition(current.status, target)
            collected = self.donation_count(session_id)
            if target is SessionStatus.CANCELLED and collected:
                block(
                    f"session {session_id} has {collected} donations; cannot cancel",
                    "session_has_donations",
                )
            self._update("collection_sessions", session_id, {"status": target.value})
            detail = f"{current.status.value}->{target.value}"
            if target is SessionStatus.CLOSED:
                detail += f" collected={collected} capacity={current.capacity}"
            self._audit(changer, f"session.{target.value}", "session", session_id, detail)
        return self.get_session(session_id)

    def session_summary(self, session_id: str) -> SessionSummary:
        session = self.get_session(session_id)
        grouped_counts = self._query(
            "SELECT status, donation_type, COUNT(*) AS n FROM donations"
            " WHERE session_id = ? GROUP BY status, donation_type",
            (session_id,),
        )
        by_status = sum_by(grouped_counts, "status")
        by_type = sum_by(grouped_counts, "donation_type")
        collected = sum(by_status.values())
        capacity = capacity_state(session, collected)
        return SessionSummary(session, collected, by_status, by_type, capacity)
