"""Hospital persistence and lifecycle."""

from __future__ import annotations

from conftest import ACTOR, refused
from veinline.hospital_store import HospitalStore
from veinline.orders import Hospital, HospitalStatus
from veinline.store import Store


def test_create_and_fetch_hospital(store: Store) -> None:
    hospitals = HospitalStore(store)
    created = hospitals.create_hospital(
        Hospital("H-1", "North General", contact="lab@north"), actor=ACTOR
    )
    assert created.status is HospitalStatus.ACTIVE
    assert hospitals.get_hospital("H-1") == created
    trail = store.audit_trail("hospital", "H-1")
    assert [row["action"] for row in trail] == ["hospital.create"]


def test_duplicate_and_missing_hospital(store: Store) -> None:
    hospitals = HospitalStore(store)
    hospitals.create_hospital(Hospital("H-1", "North General"), actor=ACTOR)
    refused(
        "duplicate_hospital",
        lambda: hospitals.create_hospital(Hospital("H-1", "Other"), actor=ACTOR),
    )
    refused("hospital_not_found", lambda: hospitals.get_hospital("H-9"))


def test_new_hospital_must_start_active(store: Store) -> None:
    hospitals = HospitalStore(store)
    suspended = Hospital("H-1", "North", status=HospitalStatus.SUSPENDED)
    refused(
        "hospital_must_start_active",
        lambda: hospitals.create_hospital(suspended, actor=ACTOR),
    )


def test_blank_actor_refused(store: Store) -> None:
    hospitals = HospitalStore(store)
    refused("blank_actor", lambda: hospitals.create_hospital(Hospital("H-1", "N"), actor=" "))


def test_suspend_reactivate_and_close(store: Store) -> None:
    hospitals = HospitalStore(store)
    hospitals.create_hospital(Hospital("H-1", "North General"), actor=ACTOR)
    assert (
        hospitals.transition_hospital("H-1", HospitalStatus.SUSPENDED, actor=ACTOR).status
        is HospitalStatus.SUSPENDED
    )
    refused("hospital_suspended", lambda: hospitals.require_ordering_hospital("H-1"))
    hospitals.transition_hospital("H-1", HospitalStatus.ACTIVE, actor=ACTOR)
    assert hospitals.require_ordering_hospital("H-1").name == "North General"
    hospitals.transition_hospital("H-1", HospitalStatus.CLOSED, actor=ACTOR)
    refused("hospital_closed", lambda: hospitals.require_ordering_hospital("H-1"))
    refused(
        "hospital_transition_forbidden",
        lambda: hospitals.transition_hospital("H-1", HospitalStatus.ACTIVE, actor=ACTOR),
    )


def test_list_hospitals_filtered_by_status(store: Store) -> None:
    hospitals = HospitalStore(store)
    hospitals.create_hospital(Hospital("H-1", "North"), actor=ACTOR)
    hospitals.create_hospital(Hospital("H-2", "South"), actor=ACTOR)
    hospitals.transition_hospital("H-2", HospitalStatus.SUSPENDED, actor=ACTOR)
    active = hospitals.list_hospitals(status=HospitalStatus.ACTIVE)
    assert [hospital.hospital_id for hospital in active] == ["H-1"]
    assert len(hospitals.list_hospitals()) == 2
    refused("bad_page", lambda: hospitals.list_hospitals(limit=0))
