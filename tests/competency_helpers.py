"""Factories for the competency suites, shared so each states its delta."""

from __future__ import annotations

from datetime import date

from veinline.competency import (
    AssessmentMethod,
    AssessmentOutcome,
    CompetencyArea,
    CompetencyAssessment,
    CompetencyDefinition,
    StaffMember,
    TrainingRecord,
)


def make_definition(competency_id: str = "COMP-TEST", *,
                    area: CompetencyArea = CompetencyArea.TESTING,
                    title: str = "Group and screen bench work",
                    method: AssessmentMethod = AssessmentMethod.OBSERVATION,
                    validity_months: int = 12) -> CompetencyDefinition:
    return CompetencyDefinition(competency_id, title, area, method, validity_months)


def make_staff(staff_id: str = "STF-1", operator_name: str = "tech-1", *,
               full_name: str = "Tess Technician", job_title: str = "biomedical scientist",
               active: bool = True) -> StaffMember:
    return StaffMember(staff_id, operator_name, full_name, job_title, active)


def make_training(training_id: str = "TRN-1", staff_id: str = "STF-1",
                  competency_id: str = "COMP-TEST", *,
                  trained_on: date = date(2026, 1, 10), trainer: str = "lead-1",
                  notes: str = "") -> TrainingRecord:
    return TrainingRecord(training_id, staff_id, competency_id, trained_on, trainer, notes=notes)


def make_assessment(assessment_id: str = "ASM-1", staff_id: str = "STF-1",
                    competency_id: str = "COMP-TEST", *,
                    assessed_on: date = date(2026, 1, 31), assessor: str = "lead-1",
                    outcome: AssessmentOutcome = AssessmentOutcome.COMPETENT,
                    evidence: str = "observed three group-and-screen runs",
                    notes: str = "") -> CompetencyAssessment:
    return CompetencyAssessment(assessment_id, staff_id, competency_id, assessed_on,
                                assessor, outcome, evidence, notes=notes)
