"""Hospital persistence and lifecycle."""

from __future__ import annotations

from conftest import ACTOR, refused
from veinline.hospital_store import HospitalStore
from veinline.orders import Hospital, HospitalStatus
from veinline.store import Store


def create(store: Store, hospital_id: str = "H-1", name: str = "North General",
           **kwargs: object) -> Hospital:
    return HospitalStore(store).create_hospital(Hospital(hospital_id, name, **kwargs),  # type: ignore[arg-type]
                                                actor=ACTOR)


def transition(store: Store, status: HospitalStatus, hospital_id: str = "H-1") -> Hospital:
    return HospitalStore(store).transition_hospital(hospital_id, status, actor=ACTOR)


def test_create_and_fetch_hospital(store: Store) -> None:
    created = create(store, contact="lab@north")
    assert created.status is HospitalStatus.ACTIVE
    assert HospitalStore(store).get_hospital("H-1") == created
    trail = store.audit_trail("hospital", "H-1")
    assert [row["action"] for row in trail] == ["hospital.create"]


def test_duplicate_and_missing_hospital(store: Store) -> None:
    create(store)
    refused("duplicate_hospital", lambda: create(store, name="Other"))
    refused("hospital_not_found", lambda: HospitalStore(store).get_hospital("H-9"))


def test_new_hospital_must_start_active(store: Store) -> None:
    refused("hospital_must_start_active",
            lambda: create(store, name="North", status=HospitalStatus.SUSPENDED))


def test_blank_actor_refused(store: Store) -> None:
    hospitals = HospitalStore(store)
    refused("blank_actor", lambda: hospitals.create_hospital(Hospital("H-1", "N"), actor=" "))


def test_suspend_reactivate_and_close(store: Store) -> None:
    hospitals = HospitalStore(store)
    create(store)
    assert transition(store, HospitalStatus.SUSPENDED).status is HospitalStatus.SUSPENDED
    refused("hospital_suspended", lambda: hospitals.require_ordering_hospital("H-1"))
    transition(store, HospitalStatus.ACTIVE)
    assert hospitals.require_ordering_hospital("H-1").name == "North General"
    transition(store, HospitalStatus.CLOSED)
    refused("hospital_closed", lambda: hospitals.require_ordering_hospital("H-1"))
    refused("hospital_transition_forbidden", lambda: transition(store, HospitalStatus.ACTIVE))


def test_list_hospitals_filtered_by_status(store: Store) -> None:
    hospitals = HospitalStore(store)
    create(store, "H-1", "North")
    create(store, "H-2", "South")
    transition(store, HospitalStatus.SUSPENDED, "H-2")
    active = hospitals.list_hospitals(status=HospitalStatus.ACTIVE)
    assert [hospital.hospital_id for hospital in active] == ["H-1"]
    assert len(hospitals.list_hospitals()) == 2
    refused("bad_page", lambda: hospitals.list_hospitals(limit=0))
