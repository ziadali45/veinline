"""Session repository: overlap, lifecycle, summary, audit."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import ACTOR, refused
from donation_helpers import collect, make_session, open_session
from veinline.session_store import SessionStore
from veinline.sessions import CollectionSession, SessionStatus
from veinline.store import Store


def create(store: Store, session_id: str = "S-1", **kwargs: object) -> CollectionSession:
    return SessionStore(store).create_session(make_session(session_id, **kwargs), actor=ACTOR)  # type: ignore[arg-type]


def transition(store: Store, status: SessionStatus, session_id: str = "S-1") -> CollectionSession:
    return SessionStore(store).transition_session(session_id, status, actor=ACTOR)


def listed_ids(store: Store, *args: object, **kwargs: object) -> list[str]:
    return [s.session_id for s in SessionStore(store).list_sessions(*args, **kwargs)]  # type: ignore[arg-type]


def test_create_and_get_session(store: Store) -> None:
    created = create(store)
    fetched = SessionStore(store).get_session("S-1")
    assert fetched == created
    assert fetched.status is SessionStatus.PLANNED
    trail = store.audit_trail("session", "S-1")
    assert [(row["action"], row["actor"]) for row in trail] == [("session.create", ACTOR)]


def test_create_session_requires_actor(store: Store) -> None:
    refused("blank_actor", lambda: SessionStore(store).create_session(make_session(), actor="  "))
    refused("session_not_found", lambda: SessionStore(store).get_session("S-1"))


def test_create_session_refuses_duplicate_id(store: Store) -> None:
    create(store)
    refused("duplicate_session", lambda: create(store, site_name="South Hall"))


def test_create_session_refuses_site_overlap(store: Store) -> None:
    create(store, "S-1")
    refused("session_overlap", lambda: create(store, "S-2", start_hour=16, end_hour=19))
    # Back-to-back and other-site sessions are fine.
    create(store, "S-3", start_hour=17, end_hour=20)
    create(store, "S-4", site_name="South Hall")
    assert listed_ids(store) == ["S-1", "S-4", "S-3"]


def test_cancelled_session_frees_the_site(store: Store) -> None:
    create(store, "S-1")
    transition(store, SessionStatus.CANCELLED)
    create(store, "S-2", start_hour=10, end_hour=12)
    assert SessionStore(store).get_session("S-2").status is SessionStatus.PLANNED


def test_create_session_must_start_planned(store: Store) -> None:
    refused("session_must_start_planned", lambda: create(store, status=SessionStatus.OPEN))


def test_list_sessions_filters_and_paging(store: Store) -> None:
    create(store, "S-1", day=date(2026, 12, 18))
    create(store, "S-2", day=date(2026, 12, 19))
    create(store, "S-3", site_name="South Hall", day=date(2026, 12, 20))
    transition(store, SessionStatus.OPEN, "S-2")
    assert listed_ids(store, SessionStatus.OPEN) == ["S-2"]
    assert listed_ids(store, site_name="north hall") == ["S-1", "S-2"]
    assert listed_ids(store, date_from=date(2026, 12, 19), date_to=date(2026, 12, 20)) == [
        "S-2",
        "S-3",
    ]
    assert listed_ids(store, limit=1, offset=1) == ["S-2"]
    refused("bad_page", lambda: SessionStore(store).list_sessions(limit=0))


def test_session_lifecycle_and_audit(store: Store) -> None:
    create(store)
    refused("invalid_session_transition", lambda: transition(store, SessionStatus.CLOSED))
    opened = transition(store, SessionStatus.OPEN)
    assert opened.status is SessionStatus.OPEN
    closed = transition(store, SessionStatus.CLOSED)
    assert closed.status is SessionStatus.CLOSED
    actions = [row["action"] for row in store.audit_trail("session", "S-1")]
    assert actions == ["session.create", "session.open", "session.closed"]
    detail = store.audit_trail("session", "S-1")[-1]["detail"]
    assert detail == "open->closed collected=0 capacity=40"
    refused("invalid_session_transition", lambda: transition(store, SessionStatus.CANCELLED))


def test_cannot_cancel_session_with_donations(store_with_donor: Store) -> None:
    open_session(store_with_donor, make_session(capacity=2))
    collect(store_with_donor, session_id="S-1")
    refused("session_has_donations", lambda: transition(store_with_donor, SessionStatus.CANCELLED))
    assert SessionStore(store_with_donor).get_session("S-1").status is SessionStatus.OPEN


def test_session_summary_counts(store_with_donor: Store) -> None:
    open_session(store_with_donor, make_session(capacity=3))
    collect(store_with_donor, "DON-1", session_id="S-1")
    summary = SessionStore(store_with_donor).session_summary("S-1")
    assert summary.donations_collected == 1
    assert summary.by_status == {"collected": 1}
    assert summary.by_type == {"whole_blood": 1}
    assert summary.capacity.places_remaining == 2
    assert not summary.capacity.is_full
    refused("session_not_found", lambda: SessionStore(store_with_donor).session_summary("S-404"))


@pytest.mark.parametrize("target", [SessionStatus.OPEN, SessionStatus.CLOSED])
def test_transition_unknown_session(store: Store, target: SessionStatus) -> None:
    refused(
        "session_not_found",
        lambda: SessionStore(store).transition_session("S-404", target, actor=ACTOR),
    )
