"""Therapeutic apheresis courses, sessions, and adverse events.

Patients and exchange prescriptions live in
``veinline.therapeutic_prescription`` and are re-exported here, so
existing imports keep working. A course is a planned series of
sessions for one patient under one prescription; progress derives
from recorded session outcomes, never stored.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.failures import block, reject
from veinline.records import Noted, RecordedBy
from veinline.therapeutic_prescription import (
    ALBUMIN_BOTTLE_ML,
    BLOOD_VOLUME_ML_PER_KG,
    MAX_HAEMATOCRIT,
    MAX_PROCESSED_ML,
    MAX_WEIGHT_GRAMS,
    MIN_HAEMATOCRIT,
    MIN_WEIGHT_GRAMS,
    PLASMA_UNIT_ML,
    RED_CELL_UNIT_RBC_ML,
    DiagnosisCategory,
    Prescription,
    ReplacementKind,
    ReplacementRequirement,
    TherapeuticPatient,
    TherapeuticProcedure,
    _CourseRef,
    _EventRef,
    _PatientRef,
    _PlannedSessions,
    _ProcedureTyped,
    _ReplacementTyped,
    _require_replacement_allowed,
    _SessionRef,
    default_replacement,
    fraction_remaining_after,
    parse_fraction,
    parse_haematocrit,
    parse_weight_kg,
    prescribe,
    replacement_requirement,
    validate_haematocrit,
    validate_patient,
)
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    require_identifier,
    require_int_range,
    require_text,
)

__all__ = [
    "ALBUMIN_BOTTLE_ML",
    "BLOOD_VOLUME_ML_PER_KG",
    "MAX_HAEMATOCRIT",
    "MAX_PROCESSED_ML",
    "MAX_WEIGHT_GRAMS",
    "MIN_HAEMATOCRIT",
    "MIN_WEIGHT_GRAMS",
    "PLASMA_UNIT_ML",
    "RED_CELL_UNIT_RBC_ML",
    "AdverseEvent",
    "AdverseKind",
    "CourseProgress",
    "CourseStatus",
    "DiagnosisCategory",
    "Prescription",
    "ReplacementKind",
    "ReplacementRequirement",
    "SessionOutcome",
    "Severity",
    "TherapeuticPatient",
    "TherapeuticProcedure",
    "TherapeuticSession",
    "TreatmentCourse",
    "check_session_replacement",
    "course_progress",
    "default_replacement",
    "fraction_remaining_after",
    "parse_fraction",
    "parse_haematocrit",
    "parse_weight_kg",
    "planned_dates",
    "prescribe",
    "prescription_for",
    "replacement_requirement",
    "requirement_for",
    "validate_adverse_event",
    "validate_course",
    "validate_haematocrit",
    "validate_patient",
    "validate_session",
]


class CourseStatus(ParseableEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class SessionOutcome(ParseableEnum):
    COMPLETED = "completed"
    STOPPED = "stopped"


class AdverseKind(ParseableEnum):
    HYPOTENSION = "hypotension"
    CITRATE_TOXICITY = "citrate_toxicity"
    ALLERGIC_REACTION = "allergic_reaction"
    VASCULAR_ACCESS = "vascular_access"
    BLEEDING = "bleeding"
    FEVER = "fever"
    OTHER = "other"


class Severity(ParseableEnum):
    MILD = "mild"
    MODERATE = "moderate"
    SEVERE = "severe"


MAX_PLANNED_SESSIONS, MAX_INTERVAL_DAYS = 30, 90


@dataclass(frozen=True)
class TreatmentCourse(_ProcedureTyped, _PatientRef, _CourseRef, Noted, _ReplacementTyped,
                      _PlannedSessions):
    """A planned run of sessions of one procedure for one patient.

    The prescription multiples ride on the course so every session
    targets the same volume from the patient's registered weight and
    haematocrit; only the multiple the procedure uses is read.
    """

    interval_days: int
    starts_on: date
    plasma_volumes: Fraction = Fraction(1)
    fraction_remaining: Fraction = Fraction(3, 10)
    blood_volumes: Fraction | None = None
    status: CourseStatus = CourseStatus.ACTIVE
    created_at: datetime | None = None
    created_by: str = ""


def validate_course(course: TreatmentCourse,
                    patient: TherapeuticPatient | None = None) -> TreatmentCourse:
    require_int_range(course.planned_sessions, "planned_sessions", minimum=1,
                      maximum=MAX_PLANNED_SESSIONS,
                      message=f"planned sessions {course.planned_sessions} outside "
                              f"1..{MAX_PLANNED_SESSIONS}")
    require_int_range(course.interval_days, "interval_days", minimum=1,
                      maximum=MAX_INTERVAL_DAYS,
                      message=f"interval {course.interval_days}d outside 1..{MAX_INTERVAL_DAYS}")
    _require_replacement_allowed(course.procedure, course.replacement_kind)
    if course.created_at is not None:
        require_aware(course.created_at)
    checked = replace(course, course_id=require_identifier(course.course_id, "course_id"),
                      patient_ref=require_identifier(course.patient_ref, "patient_ref"),
                      created_by=require_text(course.created_by, "created_by"),
                      notes=course.notes.strip())
    if patient is not None:
        prescription_for(checked, patient)  # validates the multiples in range
    return checked


def prescription_for(course: TreatmentCourse, patient: TherapeuticPatient) -> Prescription:
    if patient.patient_ref != course.patient_ref:
        reject(f"course {course.course_id} is for {course.patient_ref}, "
               f"not {patient.patient_ref}", "course_patient_mismatch")
    return prescribe(patient, course.procedure, plasma_volumes=course.plasma_volumes,
                     fraction_remaining=course.fraction_remaining,
                     blood_volumes=course.blood_volumes)


def requirement_for(course: TreatmentCourse,
                    patient: TherapeuticPatient) -> ReplacementRequirement:
    """Replacement to have on hand for one session of this course."""
    plan = prescription_for(course, patient)
    return replacement_requirement(course.procedure, course.replacement_kind, plan.target_ml)


def planned_dates(course: TreatmentCourse) -> tuple[date, ...]:
    """The schedule as planned: first session, then every interval."""
    return tuple(course.starts_on + timedelta(days=course.interval_days * index)
                 for index in range(course.planned_sessions))


@dataclass(frozen=True)
class TherapeuticSession(_PatientRef, _CourseRef, _SessionRef, Noted, RecordedBy,
                         _ReplacementTyped):
    """One performed session, on a named apheresis machine.

    ``processed_ml`` is on the procedure's volume basis (plasma
    removed, donor red cells exchanged, or whole blood processed);
    ``sequence`` is assigned by the store in recording order.
    """

    machine_id: str
    sequence: int
    performed_at: datetime
    processed_ml: int
    replacement_units: int
    outcome: SessionOutcome


def validate_session(session: TherapeuticSession) -> TherapeuticSession:
    require_aware(session.performed_at)
    require_int_range(session.sequence, "sequence", minimum=1, maximum=MAX_PLANNED_SESSIONS * 2,
                      message=f"sequence {session.sequence} implausible")
    require_int_range(session.processed_ml, "processed_ml", minimum=1, maximum=MAX_PROCESSED_ML,
                      message=f"processed {session.processed_ml}ml outside 1..{MAX_PROCESSED_ML}")
    require_int_range(session.replacement_units, "replacement_units", minimum=0, maximum=100,
                      message=f"replacement units {session.replacement_units} implausible")
    notes = session.notes.strip()
    if session.outcome is SessionOutcome.STOPPED and not notes:
        reject("a stopped session requires notes saying why", "outcome_notes_required")
    return replace(session, session_id=require_identifier(session.session_id, "session_id"),
                   course_id=require_identifier(session.course_id, "course_id"),
                   patient_ref=require_identifier(session.patient_ref, "patient_ref"),
                   machine_id=require_identifier(session.machine_id, "machine_id"),
                   recorded_by=require_text(session.recorded_by, "recorded_by"), notes=notes)


def check_session_replacement(session: TherapeuticSession,
                              procedure: TherapeuticProcedure) -> None:
    """A completed session's replacement must cover what was exchanged.

    A stopped session may legitimately have given less -- it stopped
    -- so only the kind's applicability and the none-means-zero rule
    bind it.
    """
    _require_replacement_allowed(procedure, session.replacement_kind)
    unit_ml = session.replacement_kind.unit_ml
    if unit_ml is None:
        if session.replacement_units:
            reject("no replacement kind means no replacement units", "replacement_units_given")
        return
    if session.outcome is SessionOutcome.COMPLETED:
        given = session.replacement_units * unit_ml
        if given < session.processed_ml:
            block(f"{session.replacement_units} x {session.replacement_kind.value} "
                  f"({given}ml) does not cover {session.processed_ml}ml exchanged",
                  "replacement_shortfall")


@dataclass(frozen=True)
class AdverseEvent(_SessionRef, _EventRef, Noted, RecordedBy):
    """Something that went wrong during one session, and what was done."""

    kind: AdverseKind
    severity: Severity
    occurred_at: datetime
    action_taken: str


def validate_adverse_event(event: AdverseEvent) -> AdverseEvent:
    require_aware(event.occurred_at)
    return replace(event, event_id=require_identifier(event.event_id, "event_id"),
                   session_id=require_identifier(event.session_id, "session_id"),
                   action_taken=require_text(event.action_taken, "action_taken"),
                   recorded_by=require_text(event.recorded_by, "recorded_by"),
                   notes=event.notes.strip())


@dataclass(frozen=True)
class CourseProgress(_CourseRef, _PlannedSessions):
    completed_sessions: int
    stopped_sessions: int
    remaining_sessions: int
    next_due_on: date | None
    adverse_events: int = 0


def course_progress(course: TreatmentCourse, sessions: tuple[TherapeuticSession, ...],
                    adverse_events: int = 0) -> CourseProgress:
    """Progress against the plan; only completed sessions count down.

    A stopped session is recorded and sequenced but does not fulfil
    a planned session, so the course still owes that treatment. The
    next due date follows the last session actually performed, not
    the original schedule, once treatment has started.
    """
    completed = sum(1 for item in sessions if item.outcome is SessionOutcome.COMPLETED)
    remaining = max(course.planned_sessions - completed, 0)
    if remaining == 0 or course.status is not CourseStatus.ACTIVE:
        next_due = None
    elif sessions:
        last = max(item.performed_at for item in sessions).date()
        next_due = last + timedelta(days=course.interval_days)
    else:
        next_due = course.starts_on
    return CourseProgress(course.course_id, completed,
                          len(sessions) - completed, remaining, next_due, adverse_events,
                          planned_sessions=course.planned_sessions)
