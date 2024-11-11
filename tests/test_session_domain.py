"""Session domain rules: validation, transitions, overlap, capacity."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from conftest import refused
from donation_helpers import make_session
from veinline.sessions import (
    SessionStatus,
    capacity_state,
    conflicting_sessions,
    ensure_session_transition,
    sessions_overlap,
    validate_session,
)

UTC = timezone.utc
SS = SessionStatus


def test_validate_session_normalises_text() -> None:
    session = make_session(site_name="  North Hall  ")
    cleaned = validate_session(session)
    assert cleaned.site_name == "North Hall"
    assert cleaned.status is SessionStatus.PLANNED
    assert cleaned.capacity == 40


@pytest.mark.parametrize(("overrides", "code"), [
    ({"session_id": "bad id!"}, "invalid_session_id"), ({"site_name": "   "}, "blank_site_name"),
    ({"capacity": 0}, "capacity_out_of_range"), ({"capacity": 501}, "capacity_out_of_range"),
    ({"day": date(2026, 12, 21)}, "session_date_mismatch"),
    ({"start_hour": 17, "end_hour": 9}, "end_not_after_start"),
    ({"start_hour": 9, "end_hour": 9}, "end_not_after_start")])
def test_validate_session_refuses_inconsistent_sessions(overrides: dict[str, object],
                                                        code: str) -> None:
    session = make_session(**overrides)  # type: ignore[arg-type]
    if "day" in overrides:
        # Keep starts_at on the original day so only the date disagrees.
        session = replace(make_session(), session_date=date(2026, 12, 21))
    refused(code, lambda: validate_session(session))


def test_validate_session_refuses_naive_times() -> None:
    naive = replace(make_session(), starts_at=datetime(2026, 12, 20, 9))
    refused("naive_datetime", lambda: validate_session(naive))


@pytest.mark.parametrize(("current", "target", "allowed"), [
    (SS.PLANNED, SS.OPEN, True), (SS.PLANNED, SS.CANCELLED, True), (SS.PLANNED, SS.CLOSED, False),
    (SS.PLANNED, SS.PLANNED, False), (SS.OPEN, SS.CLOSED, True), (SS.OPEN, SS.CANCELLED, True),
    (SS.OPEN, SS.OPEN, False), (SS.OPEN, SS.PLANNED, False), (SS.CLOSED, SS.OPEN, False),
    (SS.CLOSED, SS.CANCELLED, False), (SS.CANCELLED, SS.OPEN, False),
    (SS.CANCELLED, SS.CLOSED, False)])
def test_session_transition_table(current: SessionStatus, target: SessionStatus,
                                  allowed: bool) -> None:
    if allowed:
        ensure_session_transition(current, target)
    else:
        refused("invalid_session_transition", lambda: ensure_session_transition(current, target))


def test_session_status_terminal_and_blocking_flags() -> None:
    assert SessionStatus.PLANNED.blocks_site
    assert SessionStatus.OPEN.blocks_site
    assert not SessionStatus.CLOSED.blocks_site
    assert SessionStatus.CLOSED.is_terminal
    assert SessionStatus.CANCELLED.is_terminal
    assert not SessionStatus.OPEN.is_terminal
    assert SessionStatus.parse("open") is SessionStatus.OPEN
    refused("unknown_session_status", lambda: SessionStatus.parse("running"))


@pytest.mark.parametrize(("other_overrides", "expected"), [
    ({"start_hour": 16, "end_hour": 20}, True), ({"start_hour": 17, "end_hour": 20}, False),
    ({"start_hour": 5, "end_hour": 9}, False), ({"start_hour": 5, "end_hour": 10}, True),
    ({"site_name": "South Hall", "start_hour": 10, "end_hour": 12}, False),
    ({"site_name": "north hall", "start_hour": 10, "end_hour": 12}, True),
    ({"day": date(2026, 12, 21), "start_hour": 10, "end_hour": 12}, False)])
def test_sessions_overlap_rules(other_overrides: dict[str, object], expected: bool) -> None:
    first = make_session("S-1")
    second = make_session("S-2", **other_overrides)  # type: ignore[arg-type]
    assert sessions_overlap(first, second) is expected
    assert sessions_overlap(second, first) is expected


def test_conflicting_sessions_ignores_terminal_and_self() -> None:
    candidate = make_session("S-9", start_hour=10, end_hour=12)
    existing = (make_session("S-1"), make_session("S-2", status=SS.CLOSED),
                make_session("S-3", status=SS.CANCELLED),
                make_session("S-9", start_hour=10, end_hour=12),
                make_session("S-4", site_name="South Hall"))
    clashes = conflicting_sessions(candidate, existing)
    assert [item.session_id for item in clashes] == ["S-1"]


@pytest.mark.parametrize(("collected", "remaining", "full", "over_by"),
                         [(0, 40, False, 0), (1, 39, False, 0), (39, 1, False, 0),
                          (40, 0, True, 0), (43, 0, True, 3)])
def test_capacity_state_arithmetic(collected: int, remaining: int, full: bool,
                                   over_by: int) -> None:
    state = capacity_state(make_session(capacity=40), collected)
    assert (state.places_remaining, state.over_by, state.collected) == (remaining, over_by,
                                                                         collected)
    assert state.is_full is full


def test_capacity_state_refuses_negative_count() -> None:
    refused("negative_count", lambda: capacity_state(make_session(), -1))
