"""Shared seeding for retention store and CLI tests."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from pathlib import Path

import pytest

from conftest import ACTOR, TODAY, make_donor, seed_donation, seed_unit
from veinline.assessment_store import AssessmentStore
from veinline.deferrals import DeferralKind, DonorDeferral
from veinline.recruitment_store import RecruitmentStore
from veinline.retention_store import RetentionStore
from veinline.store import Store

AS_OF = date(2026, 12, 24)


def at(day: date) -> datetime:
    return datetime.combine(day, time(9, 30), tzinfo=timezone.utc)


def add_donor(store: Store, donor_id: str) -> None:
    store.add_donor(make_donor(donor_id), actor=ACTOR, today=TODAY)


def give(store: Store, donor_id: str, donation_id: str, on: date,
         units: int = 0) -> None:
    """One donation on a date, with that many derived component units."""
    seed_donation(store, donation_id, donor_id=donor_id, collected_at=at(on))
    for index in range(units):
        seed_unit(store, f"{donation_id}-U{index + 1}", donation_id,
                  collected_at=at(on))


def defer(store: Store, donor_id: str, deferral_id: str, *, recorded: date,
          until: date) -> None:
    AssessmentStore(store).record_deferral(DonorDeferral(
        deferral_id, donor_id, DeferralKind.TEMPORARY, "travel", recorded,
        ACTOR, deferred_until=until), actor=ACTOR)


def seed_retention_base(store: Store) -> None:
    """Lapsed, regular, new, opted-out, and never-donated donors.

    D-1 lapsed (last 2025-06-01, two donations, three components,
    one returned deferral), D-2 regular, D-3 new, D-4 lapsed but
    opted out, D-5 never donated.
    """
    for donor_id in ("D-1", "D-2", "D-3", "D-4", "D-5"):
        add_donor(store, donor_id)
    give(store, "D-1", "DON-1A", date(2024, 6, 1), units=2)
    give(store, "D-1", "DON-1B", date(2025, 6, 1), units=1)
    defer(store, "D-1", "DEF-1", recorded=date(2024, 7, 1),
          until=date(2024, 10, 1))
    give(store, "D-2", "DON-2A", date(2025, 1, 10), units=2)
    give(store, "D-2", "DON-2B", date(2026, 11, 1), units=2)
    give(store, "D-3", "DON-3A", date(2026, 12, 1), units=1)
    give(store, "D-4", "DON-4A", date(2025, 1, 15), units=1)
    RecruitmentStore(store).opt_out("D-4", actor=ACTOR, at=at(AS_OF))


@pytest.fixture()
def retention(store: Store) -> RetentionStore:
    seed_retention_base(store)
    return RetentionStore(store)


@pytest.fixture()
def seeded_db(db: Path) -> Path:
    with Store(db) as store:
        seed_retention_base(store)
    return db
