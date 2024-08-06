"""Session repository: overlap, lifecycle, summary, audit."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import ACTOR, refused
from donation_helpers import collect, make_session, open_session
from veinline.session_store import (
    create_session,
    get_session,
    list_sessions,
    session_summary,
    transition_session,
)
from veinline.sessions import SessionStatus
from veinline.store import Store


def test_create_and_get_session(store: Store) -> None:
    created = create_session(store, make_session(), actor=ACTOR)
    fetched = get_session(store, "S-1")
    assert fetched == created
    assert fetched.status is SessionStatus.PLANNED
    trail = store.audit_trail("session", "S-1")
    assert [(row["action"], row["actor"]) for row in trail] == [("session.create", ACTOR)]


def test_create_session_requires_actor(store: Store) -> None:
    refused("blank_actor", lambda: create_session(store, make_session(), actor="  "))
    refused("session_not_found", lambda: get_session(store, "S-1"))


def test_create_session_refuses_duplicate_id(store: Store) -> None:
    create_session(store, make_session(), actor=ACTOR)
    refused(
        "duplicate_session",
        lambda: create_session(store, make_session(site_name="South Hall"), actor=ACTOR),
    )


def test_create_session_refuses_site_overlap(store: Store) -> None:
    create_session(store, make_session("S-1"), actor=ACTOR)
    refused(
        "session_overlap",
        lambda: create_session(store, make_session("S-2", start_hour=16, end_hour=19), actor=ACTOR),
    )
    # Back-to-back and other-site sessions are fine.
    create_session(store, make_session("S-3", start_hour=17, end_hour=20), actor=ACTOR)
    create_session(store, make_session("S-4", site_name="South Hall"), actor=ACTOR)
    assert [item.session_id for item in list_sessions(store)] == ["S-1", "S-4", "S-3"]


def test_cancelled_session_frees_the_site(store: Store) -> None:
    create_session(store, make_session("S-1"), actor=ACTOR)
    transition_session(store, "S-1", SessionStatus.CANCELLED, actor=ACTOR)
    create_session(store, make_session("S-2", start_hour=10, end_hour=12), actor=ACTOR)
    assert get_session(store, "S-2").status is SessionStatus.PLANNED


def test_create_session_must_start_planned(store: Store) -> None:
    refused(
        "session_must_start_planned",
        lambda: create_session(store, make_session(status=SessionStatus.OPEN), actor=ACTOR),
    )


def test_list_sessions_filters_and_paging(store: Store) -> None:
    create_session(store, make_session("S-1", day=date(2026, 12, 18)), actor=ACTOR)
    create_session(store, make_session("S-2", day=date(2026, 12, 19)), actor=ACTOR)
    create_session(
        store, make_session("S-3", site_name="South Hall", day=date(2026, 12, 20)), actor=ACTOR
    )
    transition_session(store, "S-2", SessionStatus.OPEN, actor=ACTOR)
    assert [s.session_id for s in list_sessions(store, SessionStatus.OPEN)] == ["S-2"]
    assert [s.session_id for s in list_sessions(store, site_name="north hall")] == ["S-1", "S-2"]
    ranged = list_sessions(store, date_from=date(2026, 12, 19), date_to=date(2026, 12, 20))
    assert [s.session_id for s in ranged] == ["S-2", "S-3"]
    assert [s.session_id for s in list_sessions(store, limit=1, offset=1)] == ["S-2"]
    refused("bad_page", lambda: list_sessions(store, limit=0))


def test_session_lifecycle_and_audit(store: Store) -> None:
    create_session(store, make_session(), actor=ACTOR)
    refused(
        "invalid_session_transition",
        lambda: transition_session(store, "S-1", SessionStatus.CLOSED, actor=ACTOR),
    )
    opened = transition_session(store, "S-1", SessionStatus.OPEN, actor=ACTOR)
    assert opened.status is SessionStatus.OPEN
    closed = transition_session(store, "S-1", SessionStatus.CLOSED, actor=ACTOR)
    assert closed.status is SessionStatus.CLOSED
    actions = [row["action"] for row in store.audit_trail("session", "S-1")]
    assert actions == ["session.create", "session.open", "session.closed"]
    detail = store.audit_trail("session", "S-1")[-1]["detail"]
    assert detail == "open->closed collected=0 capacity=40"
    refused(
        "invalid_session_transition",
        lambda: transition_session(store, "S-1", SessionStatus.CANCELLED, actor=ACTOR),
    )


def test_cannot_cancel_session_with_donations(store_with_donor: Store) -> None:
    open_session(store_with_donor, make_session(capacity=2))
    collect(store_with_donor, session_id="S-1")
    refused(
        "session_has_donations",
        lambda: transition_session(store_with_donor, "S-1", SessionStatus.CANCELLED, actor=ACTOR),
    )
    assert get_session(store_with_donor, "S-1").status is SessionStatus.OPEN


def test_session_summary_counts(store_with_donor: Store) -> None:
    open_session(store_with_donor, make_session(capacity=3))
    collect(store_with_donor, "DON-1", session_id="S-1")
    summary = session_summary(store_with_donor, "S-1")
    assert summary.donations_collected == 1
    assert summary.by_status == {"collected": 1}
    assert summary.by_type == {"whole_blood": 1}
    assert summary.capacity.places_remaining == 2
    assert not summary.capacity.is_full
    refused("session_not_found", lambda: session_summary(store_with_donor, "S-404"))


@pytest.mark.parametrize("target", [SessionStatus.OPEN, SessionStatus.CLOSED])
def test_transition_unknown_session(store: Store, target: SessionStatus) -> None:
    refused("session_not_found", lambda: transition_session(store, "S-404", target, actor=ACTOR))
