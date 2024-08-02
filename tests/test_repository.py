"""The repository helpers refuse identifiers outside the allowlist."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

import pytest

from conftest import raises_code
from veinline.blood import BloodGroup
from veinline.records import from_row, render_values
from veinline.repository import fetch, insert, page, require_new, update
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
    with raises_code("storage_error"):
        call(store)  # type: ignore[operator]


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
