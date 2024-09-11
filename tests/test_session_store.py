"""Session repository: overlap, lifecycle, summary, audit."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import ACTOR, refused
from donation_helpers import collect, make_session, open_session
from veinline.session_store import SessionStore
from veinline.sessions import SessionStatus
from veinline.store import Store


def test_create_and_get_session(store: Store) -> None:
    sessions = SessionStore(store)
    created = sessions.create_session(make_session(), actor=ACTOR)
    fetched = sessions.get_session("S-1")
    assert fetched == created
    assert fetched.status is SessionStatus.PLANNED
    trail = store.audit_trail("session", "S-1")
    assert [(row["action"], row["actor"]) for row in trail] == [("session.create", ACTOR)]


def test_create_session_requires_actor(store: Store) -> None:
    sessions = SessionStore(store)
    refused("blank_actor", lambda: sessions.create_session(make_session(), actor="  "))
    refused("session_not_found", lambda: sessions.get_session("S-1"))


def test_create_session_refuses_duplicate_id(store: Store) -> None:
    sessions = SessionStore(store)
    sessions.create_session(make_session(), actor=ACTOR)
    refused(
        "duplicate_session",
        lambda: sessions.create_session(make_session(site_name="South Hall"), actor=ACTOR),
    )


def test_create_session_refuses_site_overlap(store: Store) -> None:
    sessions = SessionStore(store)
    sessions.create_session(make_session("S-1"), actor=ACTOR)
    refused(
        "session_overlap",
        lambda: sessions.create_session(
            make_session("S-2", start_hour=16, end_hour=19), actor=ACTOR
        ),
    )
    # Back-to-back and other-site sessions are fine.
    sessions.create_session(make_session("S-3", start_hour=17, end_hour=20), actor=ACTOR)
    sessions.create_session(make_session("S-4", site_name="South Hall"), actor=ACTOR)
    assert [item.session_id for item in sessions.list_sessions()] == ["S-1", "S-4", "S-3"]


def test_cancelled_session_frees_the_site(store: Store) -> None:
    sessions = SessionStore(store)
    sessions.create_session(make_session("S-1"), actor=ACTOR)
    sessions.transition_session("S-1", SessionStatus.CANCELLED, actor=ACTOR)
    sessions.create_session(make_session("S-2", start_hour=10, end_hour=12), actor=ACTOR)
    assert sessions.get_session("S-2").status is SessionStatus.PLANNED


def test_create_session_must_start_planned(store: Store) -> None:
    sessions = SessionStore(store)
    refused(
        "session_must_start_planned",
        lambda: sessions.create_session(make_session(status=SessionStatus.OPEN), actor=ACTOR),
    )


def test_list_sessions_filters_and_paging(store: Store) -> None:
    sessions = SessionStore(store)
    sessions.create_session(make_session("S-1", day=date(2026, 12, 18)), actor=ACTOR)
    sessions.create_session(make_session("S-2", day=date(2026, 12, 19)), actor=ACTOR)
    south = make_session("S-3", site_name="South Hall", day=date(2026, 12, 20))
    sessions.create_session(south, actor=ACTOR)
    sessions.transition_session("S-2", SessionStatus.OPEN, actor=ACTOR)
    assert [s.session_id for s in sessions.list_sessions(SessionStatus.OPEN)] == ["S-2"]
    assert [s.session_id for s in sessions.list_sessions(site_name="north hall")] == ["S-1", "S-2"]
    ranged = sessions.list_sessions(date_from=date(2026, 12, 19), date_to=date(2026, 12, 20))
    assert [s.session_id for s in ranged] == ["S-2", "S-3"]
    assert [s.session_id for s in sessions.list_sessions(limit=1, offset=1)] == ["S-2"]
    refused("bad_page", lambda: sessions.list_sessions(limit=0))


def test_session_lifecycle_and_audit(store: Store) -> None:
    sessions = SessionStore(store)
    sessions.create_session(make_session(), actor=ACTOR)
    refused(
        "invalid_session_transition",
        lambda: sessions.transition_session("S-1", SessionStatus.CLOSED, actor=ACTOR),
    )
    opened = sessions.transition_session("S-1", SessionStatus.OPEN, actor=ACTOR)
    assert opened.status is SessionStatus.OPEN
    closed = sessions.transition_session("S-1", SessionStatus.CLOSED, actor=ACTOR)
    assert closed.status is SessionStatus.CLOSED
    actions = [row["action"] for row in store.audit_trail("session", "S-1")]
    assert actions == ["session.create", "session.open", "session.closed"]
    detail = store.audit_trail("session", "S-1")[-1]["detail"]
    assert detail == "open->closed collected=0 capacity=40"
    refused(
        "invalid_session_transition",
        lambda: sessions.transition_session("S-1", SessionStatus.CANCELLED, actor=ACTOR),
    )


def test_cannot_cancel_session_with_donations(store_with_donor: Store) -> None:
    sessions = SessionStore(store_with_donor)
    open_session(store_with_donor, make_session(capacity=2))
    collect(store_with_donor, session_id="S-1")
    refused(
        "session_has_donations",
        lambda: sessions.transition_session("S-1", SessionStatus.CANCELLED, actor=ACTOR),
    )
    assert sessions.get_session("S-1").status is SessionStatus.OPEN


def test_session_summary_counts(store_with_donor: Store) -> None:
    sessions = SessionStore(store_with_donor)
    open_session(store_with_donor, make_session(capacity=3))
    collect(store_with_donor, "DON-1", session_id="S-1")
    summary = sessions.session_summary("S-1")
    assert summary.donations_collected == 1
    assert summary.by_status == {"collected": 1}
    assert summary.by_type == {"whole_blood": 1}
    assert summary.capacity.places_remaining == 2
    assert not summary.capacity.is_full
    refused("session_not_found", lambda: sessions.session_summary("S-404"))


@pytest.mark.parametrize("target", [SessionStatus.OPEN, SessionStatus.CLOSED])
def test_transition_unknown_session(store: Store, target: SessionStatus) -> None:
    sessions = SessionStore(store)
    refused("session_not_found", lambda: sessions.transition_session("S-404", target, actor=ACTOR))
