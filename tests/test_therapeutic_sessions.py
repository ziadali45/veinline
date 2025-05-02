"""Session recording on machines, adverse events, course completion."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from apheresis_helpers import register as register_machine
from conftest import ACTOR, refused
from therapeutic_helpers import make_course, make_session, seed_patient_course
from veinline import therapeutic as th
from veinline.apheresis import MachineStatus
from veinline.apheresis_store import ApheresisStore
from veinline.store import Store
from veinline.therapeutic_store import TherapeuticStore

WHEN = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)


@pytest.fixture()
def ready(store: Store) -> TherapeuticStore:
    register_machine(store)
    return seed_patient_course(store)


def test_record_session_sequences_and_progress(ready: TherapeuticStore) -> None:
    first = ready.record_session(make_session(sequence=99), actor=ACTOR)
    assert (first.sequence, first.patient_ref, first.recorded_by) == (1, "TP-1", ACTOR)
    second = ready.record_session(
        make_session("THS-2", performed_at=WHEN + timedelta(days=2)), actor=ACTOR)
    assert second.sequence == 2
    assert [s.session_id for s in ready.list_sessions(course_id="CRS-1")] == ["THS-1", "THS-2"]
    assert len(ready.list_sessions(patient_ref="TP-1", machine_id="APH-1")) == 2
    progress = ready.progress("CRS-1")
    assert (progress.completed_sessions, progress.remaining_sessions) == (2, 3)
    assert progress.next_due_on == date(2027, 1, 1)
    refused("duplicate_session", lambda: ready.record_session(make_session(), actor=ACTOR))
    refused("session_not_found", lambda: ready.get_session("THS-9"))


def test_record_session_refusals(ready: TherapeuticStore, store: Store) -> None:
    refused("course_not_found", lambda: ready.record_session(
        make_session(course_id="CRS-9"), actor=ACTOR))
    refused("session_patient_mismatch", lambda: ready.record_session(
        make_session(patient_ref="TP-2"), actor=ACTOR))
    refused("machine_not_found", lambda: ready.record_session(
        make_session(machine_id="APH-9"), actor=ACTOR))
    refused("session_before_course_start", lambda: ready.record_session(
        make_session(performed_at=WHEN - timedelta(days=1)), actor=ACTOR))
    refused("replacement_shortfall", lambda: ready.record_session(
        make_session(replacement_units=8), actor=ACTOR))
    ApheresisStore(store).transition_machine("APH-1", MachineStatus.MAINTENANCE, actor=ACTOR)
    refused("machine_not_active", lambda: ready.record_session(make_session(), actor=ACTOR))
    assert ready.list_sessions() == ()


def test_stopped_session_does_not_fulfil_course(ready: TherapeuticStore,
                                                store: Store) -> None:
    therapeutic = ready
    therapeutic.add_course(make_course("CRS-2", planned_sessions=1), actor=ACTOR)
    stopped = make_session(course_id="CRS-2", outcome=th.SessionOutcome.STOPPED,
                           processed_ml=1500, replacement_units=3, notes="access lost")
    therapeutic.record_session(stopped, actor=ACTOR)
    assert therapeutic.get_course("CRS-2").status is th.CourseStatus.ACTIVE
    assert therapeutic.progress("CRS-2").remaining_sessions == 1
    therapeutic.record_session(
        make_session("THS-2", course_id="CRS-2", performed_at=WHEN + timedelta(days=2)),
        actor=ACTOR)
    assert therapeutic.get_course("CRS-2").status is th.CourseStatus.COMPLETED
    progress = therapeutic.progress("CRS-2")
    assert (progress.completed_sessions, progress.stopped_sessions,
            progress.next_due_on) == (1, 1, None)
    refused("course_not_active", lambda: therapeutic.record_session(
        make_session("THS-3", course_id="CRS-2", performed_at=WHEN + timedelta(days=4)),
        actor=ACTOR))
    rows = store.query("SELECT action FROM audit_log WHERE entity_id = 'CRS-2'"
                       " ORDER BY audit_id")
    assert [row["action"] for row in rows] == ["therapeutic_course.add",
                                               "therapeutic_course.completed"]


def test_adverse_events_attach_to_session(ready: TherapeuticStore) -> None:
    ready.record_session(make_session(), actor=ACTOR)
    event = th.AdverseEvent("ADV-1", "THS-1", th.AdverseKind.HYPOTENSION, th.Severity.MODERATE,
                            WHEN + timedelta(hours=1), "slowed exchange, fluids given",
                            recorded_by="x")
    stored = ready.record_adverse_event(event, actor=ACTOR)
    assert stored.recorded_by == ACTOR
    assert [e.event_id for e in ready.list_adverse_events(session_id="THS-1")] == ["ADV-1"]
    assert [e.event_id for e in ready.list_adverse_events(course_id="CRS-1")] == ["ADV-1"]
    assert ready.progress("CRS-1").adverse_events == 1
    refused("duplicate_event", lambda: ready.record_adverse_event(event, actor=ACTOR))
    refused("session_not_found", lambda: ready.record_adverse_event(
        th.AdverseEvent("ADV-2", "THS-9", th.AdverseKind.FEVER, th.Severity.MILD,
                        WHEN, "observed", recorded_by=ACTOR), actor=ACTOR))
    for event_id, occurred in [("ADV-3", WHEN + timedelta(days=2)),
                               ("ADV-4", WHEN - timedelta(hours=1))]:
        late = th.AdverseEvent(event_id, "THS-1", th.AdverseKind.FEVER, th.Severity.MILD,
                               occurred, "observed", recorded_by=ACTOR)
        refused("adverse_outside_session",
                lambda late=late: ready.record_adverse_event(late, actor=ACTOR))
