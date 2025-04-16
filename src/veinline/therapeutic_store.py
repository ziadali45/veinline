"""Persistence for therapeutic apheresis patients and courses.

Every write runs its rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor. Sessions name a
registered apheresis machine, so therapeutic work shares the machine
registry with donor appointments even though the procedure
vocabularies differ; only an active machine may take a session.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from veinline.apheresis import MachineStatus
from veinline.apheresis_store import ApheresisStore
from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository
from veinline.therapeutic import (
    AdverseEvent,
    CourseProgress,
    CourseStatus,
    DiagnosisCategory,
    Prescription,
    ReplacementRequirement,
    SessionOutcome,
    TherapeuticPatient,
    TherapeuticProcedure,
    TherapeuticSession,
    TreatmentCourse,
    check_session_replacement,
    course_progress,
    prescription_for,
    requirement_for,
    validate_adverse_event,
    validate_course,
    validate_patient,
    validate_session,
)
from veinline.timeutil import utc_now
from veinline.validation import validate_page


@dataclass(frozen=True)
class CoursePlan:
    """A course with the per-session prescription it implies."""

    course: TreatmentCourse
    patient: TherapeuticPatient
    prescription: Prescription
    requirement: ReplacementRequirement


def _require_active(course: TreatmentCourse, message: str, code: str) -> None:
    if course.status is not CourseStatus.ACTIVE:
        block(message, code)


_ADVERSE_FROM = ("therapeutic_adverse_events e"
                 " JOIN therapeutic_sessions s ON s.session_id = e.session_id")


class TherapeuticStore(Repository):
    """Therapeutic patients, courses, and sessions over a shared store."""

    def _require_patient(self, patient_ref: str | None) -> None:
        if patient_ref is not None:
            self.get_patient(patient_ref)

    def _require_course(self, course_id: str | None) -> None:
        if course_id is not None:
            self.get_course(course_id)

    def get_patient(self, patient_ref: str) -> TherapeuticPatient:
        return self._get("therapeutic_patients", patient_ref.strip(), "patient_not_found",
                         TherapeuticPatient)

    def register_patient(self, patient: TherapeuticPatient, *,
                         actor: str) -> TherapeuticPatient:
        with self._write(actor, at=patient.registered_at) as registrar:
            stored = validate_patient(replace(patient, registered_by=registrar))
            self._require_new("therapeutic_patients", stored.patient_ref, "duplicate_patient")
            self._insert("therapeutic_patients", stored)
            self._audit_event(registrar, "therapeutic_patient.add", stored.patient_ref,
                              f"{stored.diagnosis.value} {stored.weight_grams}g "
                              f"haematocrit {stored.haematocrit}")
        return stored

    def list_patients(self, *, diagnosis: DiagnosisCategory | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[TherapeuticPatient, ...]:
        return self._page("therapeutic_patients", {"diagnosis": diagnosis}, "patient_ref",
                          TherapeuticPatient, limit=limit, offset=offset)

    def get_course(self, course_id: str) -> TreatmentCourse:
        return self._get("therapeutic_courses", course_id.strip(), "course_not_found",
                         TreatmentCourse)

    def add_course(self, course: TreatmentCourse, *, actor: str,
                   at: datetime | None = None) -> CoursePlan:
        """Open a course after checking its prescription against the patient."""
        created = course.created_at or at or utc_now()
        with self._write(actor, at=created) as creator:
            patient = self.get_patient(course.patient_ref)
            _require_active(course, "a new course starts active", "course_must_start_active")
            stored = validate_course(replace(course, created_at=created, created_by=creator),
                                     patient)
            self._require_new("therapeutic_courses", stored.course_id, "duplicate_course")
            self._insert("therapeutic_courses", stored)
            plan = self._plan(stored, patient)
            self._audit_event(creator, "therapeutic_course.add", stored.course_id,
                              f"{stored.patient_ref} {stored.procedure.value} "
                              f"{stored.planned_sessions} sessions every "
                              f"{stored.interval_days}d from {stored.starts_on.isoformat()}, "
                              f"target {plan.prescription.target_ml}ml")
        return plan

    def _plan(self, course: TreatmentCourse, patient: TherapeuticPatient) -> CoursePlan:
        return CoursePlan(course, patient, prescription_for(course, patient),
                          requirement_for(course, patient))

    def course_plan(self, course_id: str) -> CoursePlan:
        course = self.get_course(course_id)
        return self._plan(course, self.get_patient(course.patient_ref))

    def list_courses(self, *, patient_ref: str | None = None,
                     status: CourseStatus | None = None,
                     procedure: TherapeuticProcedure | None = None, limit: int = 100,
                     offset: int = 0) -> tuple[TreatmentCourse, ...]:
        self._require_patient(patient_ref)
        filters: dict[str, object] = {"patient_ref": patient_ref, "status": status,
                                      "procedure": procedure}
        return self._page("therapeutic_courses", filters, "starts_on, course_id",
                          TreatmentCourse, limit=limit, offset=offset)

    def get_session(self, session_id: str) -> TherapeuticSession:
        return self._get("therapeutic_sessions", session_id.strip(), "session_not_found",
                         TherapeuticSession)

    def list_sessions(self, *, course_id: str | None = None, patient_ref: str | None = None,
                      machine_id: str | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[TherapeuticSession, ...]:
        self._require_course(course_id)
        self._require_patient(patient_ref)
        filters: dict[str, object] = {"course_id": course_id, "patient_ref": patient_ref,
                                      "machine_id": machine_id}
        return self._page("therapeutic_sessions", filters, "performed_at, session_id",
                          TherapeuticSession, limit=limit, offset=offset)

    def record_session(self, session: TherapeuticSession, *,
                       actor: str) -> TherapeuticSession:
        """Record one performed session and close the course when fulfilled.

        The patient is the course's patient, the sequence is the
        next in recording order, and the machine must be registered
        and active. A stopped session does not count toward the
        planned total; the session that completes it closes the
        course in the same transaction.
        """
        with self._write(actor, at=session.performed_at) as recorder:
            course = self.get_course(session.course_id)
            _require_active(course, f"course {course.course_id} is {course.status.value}",
                            "course_not_active")
            if session.patient_ref and session.patient_ref != course.patient_ref:
                block(f"course {course.course_id} is for {course.patient_ref}, "
                      f"not {session.patient_ref}", "session_patient_mismatch")
            machine = ApheresisStore(self._store).get_machine(session.machine_id)
            if machine.status is not MachineStatus.ACTIVE:
                block(f"machine {machine.machine_id} is {machine.status.value}, not active",
                      "machine_not_active")
            if session.performed_at.date() < course.starts_on:
                block(f"session on {session.performed_at.date().isoformat()} precedes "
                      f"course start {course.starts_on.isoformat()}",
                      "session_before_course_start")
            sequence = self._next_sequence("therapeutic_sessions", "course_id", course.course_id)
            stored = validate_session(replace(session, patient_ref=course.patient_ref,
                                              sequence=sequence, recorded_by=recorder))
            check_session_replacement(stored, course.procedure)
            self._require_new("therapeutic_sessions", stored.session_id, "duplicate_session")
            self._insert("therapeutic_sessions", stored)
            self._audit_event(recorder, "therapeutic_session.record", stored.session_id,
                              f"{course.course_id} #{sequence} {course.procedure.value} "
                              f"{stored.processed_ml}ml on {stored.machine_id} "
                              f"{stored.outcome.value}")
            if stored.outcome is SessionOutcome.COMPLETED:
                done = self._count(
                    "SELECT COUNT(*) FROM therapeutic_sessions WHERE course_id = ?"
                    " AND outcome = 'completed'", (course.course_id,))
                if done >= course.planned_sessions:
                    self._update("therapeutic_courses", course.course_id,
                                 {"status": CourseStatus.COMPLETED.value})
                    self._audit_event(recorder, "therapeutic_course.completed",
                                      course.course_id,
                                      f"{done} completed sessions fulfilled the course")
        return stored

    def record_adverse_event(self, event: AdverseEvent, *, actor: str) -> AdverseEvent:
        """Record an adverse event against the session it happened in.

        The event must fall within a day of the session start: an
        event dated before the procedure or days after it belongs
        to a different record, not this session's.
        """
        with self._write(actor, at=event.occurred_at) as recorder:
            session = self.get_session(event.session_id)
            if not session.performed_at <= event.occurred_at <= (
                    session.performed_at + timedelta(hours=24)):
                block(f"adverse event at {event.occurred_at.isoformat()} is outside "
                      f"session {session.session_id} on "
                      f"{session.performed_at.date().isoformat()}",
                      "adverse_outside_session")
            stored = validate_adverse_event(replace(event, recorded_by=recorder))
            self._require_new("therapeutic_adverse_events", stored.event_id, "duplicate_event")
            self._insert("therapeutic_adverse_events", stored)
            self._audit_event(recorder, "therapeutic_adverse_event.record", stored.event_id,
                              f"{stored.session_id} {stored.kind.value} "
                              f"{stored.severity.value}: {stored.action_taken}")
        return stored

    def list_adverse_events(self, *, session_id: str | None = None,
                            course_id: str | None = None, limit: int = 100,
                            offset: int = 0) -> tuple[AdverseEvent, ...]:
        if course_id is None:
            if session_id is not None:
                self.get_session(session_id)  # must exist to list its events
            return self._page("therapeutic_adverse_events", {"session_id": session_id},
                              "occurred_at, event_id", AdverseEvent, limit=limit, offset=offset)
        self.get_course(course_id)
        validate_page(limit, offset)
        rows = self._query(
            f"SELECT e.* FROM {_ADVERSE_FROM}"
            " WHERE s.course_id = ? ORDER BY e.occurred_at, e.event_id LIMIT ? OFFSET ?",
            (course_id, limit, offset))
        return tuple(from_row(AdverseEvent, row) for row in rows)

    def progress(self, course_id: str) -> CourseProgress:
        course = self.get_course(course_id.strip())
        sessions = self.list_sessions(course_id=course_id, limit=1000)
        adverse = self._count(f"SELECT COUNT(*) FROM {_ADVERSE_FROM} WHERE s.course_id = ?",
                              (course_id,))
        return course_progress(course, sessions, adverse)
