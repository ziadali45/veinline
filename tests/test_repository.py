"""The repository helpers refuse identifiers outside the allowlist."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

import pytest

from conftest import refused
from veinline.blood import BloodGroup
from veinline.records import from_row, render_values
from veinline.repository import (
    Repository,
    fetch,
    get_record,
    insert,
    insert_record,
    page,
    page_records,
    require_new,
    update,
)
from veinline.sessions import CollectionSession, SessionStatus
from veinline.store import Store


@dataclass(frozen=True)
class Sample:
    sample_id: str
    blood_group: BloodGroup
    taken_on: date
    taken_at: datetime
    volume_ml: int
    ratio: float
    eligible: bool
    reason_codes: tuple[str, ...]
    notes: str | None


@pytest.mark.parametrize(
    "call",
    [
        lambda store: fetch(store, "donors; DROP TABLE donors", "D-1", "x"),
        lambda store: require_new(store, "audit_log", "1", "x"),
        lambda store: insert(store, "donations", {"donation_id) VALUES (1": "x"}),
        lambda store: update(store, "donations", "DON-1", {"status = 'x' --": "y"}),
        lambda store: page(store, "donations", [], "collected_at; DROP TABLE donations", (10, 0)),
        lambda store: page(store, "donations", [], "collected_at SIDEWAYS", (10, 0)),
    ],
)
def test_identifiers_outside_allowlist_fail_typed(store: Store, call: object) -> None:
    refused("storage_error", lambda: call(store))


def test_from_row_round_trips_render_values(store: Store) -> None:
    sample = Sample(
        "S-1",
        BloodGroup.O_NEG,
        date(2026, 12, 24),
        datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc),
        450,
        0.5,
        True,
        ("low_hb",),
        None,
    )
    values = render_values(sample, storage=True)
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    store.execute("CREATE TABLE sample (" + ", ".join(values) + ")")
    store.execute(f"INSERT INTO sample ({columns}) VALUES ({placeholders})", tuple(values.values()))
    row = store.query_one("SELECT * FROM sample")
    assert row is not None
    assert from_row(Sample, row) == sample
    assert from_row(Sample, row, notes="derived").notes == "derived"


def test_record_helpers_round_trip_a_session(store: Store) -> None:
    session = CollectionSession(
        session_id="SES-1",
        site_name="North Hall",
        session_date=date(2026, 12, 24),
        starts_at=datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc),
        capacity=40,
        lead_actor="nurse-1",
        status=SessionStatus.PLANNED,
    )
    insert_record(store, "collection_sessions", session)
    fetched = get_record(
        store, "collection_sessions", "SES-1", "session_not_found", CollectionSession
    )
    assert fetched == session
    listed = page_records(
        store,
        "collection_sessions",
        [("status = ?", "planned")],
        "session_id",
        (10, 0),
        record_type=CollectionSession,
    )
    assert listed == (session,)
    refused(
        "session_not_found",
        lambda: get_record(
            store, "collection_sessions", "SES-9", "session_not_found", CollectionSession
        ),
    )


def test_repository_helpers_page_and_count(store: Store) -> None:
    repository = Repository(store)
    session = CollectionSession(
        session_id="SES-2",
        site_name="South Hall",
        session_date=date(2026, 12, 25),
        starts_at=datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 25, 13, 0, tzinfo=timezone.utc),
        capacity=25,
        lead_actor="nurse-2",
        status=SessionStatus.OPEN,
    )
    repository._insert("collection_sessions", session)
    assert repository._count("SELECT COUNT(*) FROM collection_sessions") == 1
    assert repository._exists("SELECT 1 FROM collection_sessions WHERE session_id = ?", ("SES-2",))
    open_sessions = repository._page(
        "collection_sessions",
        {"status": SessionStatus.OPEN, "site_name": None},
        "session_id",
        CollectionSession,
        limit=10,
    )
    assert open_sessions == (session,)
    fetched = repository._get(
        "collection_sessions", "SES-2", "session_not_found", CollectionSession
    )
    assert fetched.site_name == "South Hall"
