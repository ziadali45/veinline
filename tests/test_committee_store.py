"""Store: committee meetings recorded, audited, listed."""

from __future__ import annotations

from fractions import Fraction

import pytest

from committee_helpers import make_meeting
from conftest import ACTOR, refused
from veinline.committee_store import CommitteeStore
from veinline.hospital_store import HospitalStore
from veinline.orders import Hospital
from veinline.store import Store


@pytest.fixture()
def committee_store(store: Store) -> CommitteeStore:
    HospitalStore(store).create_hospital(
        Hospital("H-1", "North General"), actor=ACTOR)
    return CommitteeStore(store)


def test_migration_v57_tables(store: Store) -> None:
    assert store.schema_version == 57
    tables = {str(row[0]) for row in store.query(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"committee_meetings", "committee_actions"} <= tables


def test_record_meeting_round_trip_and_audit(
        committee_store: CommitteeStore, store: Store) -> None:
    recorded = committee_store.record_meeting(make_meeting(), actor=ACTOR)
    assert recorded.actor == ACTOR and recorded.quorate
    assert recorded.agenda_items[0] == "kpi_pack"
    assert recorded.kpi.wastage_rate == Fraction(3, 100)
    assert committee_store.get_meeting("HTC-1") == recorded
    assert committee_store.list_meetings(hospital_id="H-1") == (recorded,)
    assert committee_store.list_meetings(hospital_id="H-2") == ()
    rows = store.query("SELECT action, entity_type, entity_id FROM audit_log"
                       " WHERE entity_id = 'HTC-1'")
    assert [(row[0], row[1]) for row in rows] == [("committee.meeting", "committee")]


def test_record_meeting_refusals(committee_store: CommitteeStore) -> None:
    committee_store.record_meeting(make_meeting(), actor=ACTOR)
    refused("duplicate_committee_meeting",
            lambda: committee_store.record_meeting(make_meeting(), actor=ACTOR))
    refused("hospital_not_found", lambda: committee_store.record_meeting(
        make_meeting("HTC-2", hospital_id="H-9"), actor=ACTOR))
    refused("blank_actor", lambda: committee_store.record_meeting(
        make_meeting("HTC-3"), actor="  "))
    refused("committee_meeting_not_found",
            lambda: committee_store.get_meeting("HTC-9"))
