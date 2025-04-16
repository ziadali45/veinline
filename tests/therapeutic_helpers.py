"""Factories for therapeutic apheresis tests, on the conftest clock."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import ACTOR, NOW
from veinline.store import Store
from veinline.therapeutic import (
    DiagnosisCategory,
    ReplacementKind,
    SessionOutcome,
    TherapeuticPatient,
    TherapeuticProcedure,
    TherapeuticSession,
    TreatmentCourse,
)
from veinline.therapeutic_store import TherapeuticStore

# 70 kg at haematocrit 0.40: blood 4900 ml, plasma 2940, red cells 1960.
PATIENT = TherapeuticPatient("TP-1", DiagnosisCategory.NEUROLOGICAL, 70_000, Fraction(2, 5),
                             NOW, ACTOR)


def _changed(record: object, changes: dict[str, object]) -> object:
    return replace(record, **changes)  # type: ignore[arg-type]


def make_patient(patient_ref: str = "TP-1", **changes: object) -> TherapeuticPatient:
    return _changed(PATIENT, {"patient_ref": patient_ref, **changes})  # type: ignore[return-value]


def make_course(course_id: str = "CRS-1", **changes: object) -> TreatmentCourse:
    course_base = TreatmentCourse(course_id, "TP-1", TherapeuticProcedure.PLASMA_EXCHANGE, 2,
                           date(2026, 12, 28), planned_sessions=5,
                           replacement_kind=ReplacementKind.ALBUMIN,
                           plasma_volumes=Fraction(3, 2), created_at=NOW, created_by=ACTOR)
    return _changed(course_base, changes)  # type: ignore[return-value]


def make_session(session_id: str = "THS-1", **changes: object) -> TherapeuticSession:
    session_base = TherapeuticSession(session_id, "CRS-1", "TP-1", "APH-1", 1,
                              datetime(2026, 12, 28, 10, tzinfo=timezone.utc), 4410,
                              9, SessionOutcome.COMPLETED,
                              replacement_kind=ReplacementKind.ALBUMIN, recorded_by=ACTOR)
    return _changed(session_base, changes)  # type: ignore[return-value]


def seed_patient_course(store: Store) -> TherapeuticStore:
    """Patient TP-1 and plasma course CRS-1 (5 x 1.5 volumes) registered."""
    therapeutic = TherapeuticStore(store)
    therapeutic.register_patient(PATIENT, actor=ACTOR)
    therapeutic.add_course(make_course(), actor=ACTOR)
    return therapeutic
