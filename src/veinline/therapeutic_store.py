"""Persistence for therapeutic apheresis patients and courses.

Every write runs its rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor. Sessions name a
registered apheresis machine, so therapeutic work shares the machine
registry with donor appointments even though the procedure
vocabularies differ; only an active machine may take a session.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline.failures import block
from veinline.repository import Repository
from veinline.therapeutic import (
    CourseStatus,
    DiagnosisCategory,
    Prescription,
    ReplacementRequirement,
    TherapeuticPatient,
    TherapeuticProcedure,
    TreatmentCourse,
    prescription_for,
    requirement_for,
    validate_course,
    validate_patient,
)
from veinline.timeutil import utc_now


@dataclass(frozen=True)
class CoursePlan:
    """A course with the per-session prescription it implies."""

    course: TreatmentCourse
    patient: TherapeuticPatient
    prescription: Prescription
    requirement: ReplacementRequirement


class TherapeuticStore(Repository):
    """Therapeutic patients, courses, and sessions over a shared store."""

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
            if course.status is not CourseStatus.ACTIVE:
                block("a new course starts active", "course_must_start_active")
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
        if patient_ref is not None:
            self.get_patient(patient_ref)
        filters: dict[str, object] = {"patient_ref": patient_ref, "status": status,
                                      "procedure": procedure}
        return self._page("therapeutic_courses", filters, "starts_on, course_id",
                          TreatmentCourse, limit=limit, offset=offset)
