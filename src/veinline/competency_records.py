"""Competency definitions, staff, training, and assessment records.

Split from veinline.competency, which keeps derived standing,
matrix, and authorisation and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline import validation
from veinline.records import Noted
from veinline.timeutil import add_months


class CompetencyArea(validation.ParseableEnum):
    COLLECTION = "collection"
    TESTING = "testing"
    COMPONENTS = "components"
    INVENTORY = "inventory"
    DISPATCH = "dispatch"
    CLINICAL = "clinical"


class AssessmentMethod(validation.ParseableEnum):
    OBSERVATION = "observation"
    EXAMINATION = "examination"
    SIMULATION = "simulation"
    PORTFOLIO = "portfolio"


class AssessmentOutcome(validation.ParseableEnum):
    COMPETENT = "competent"
    NOT_YET = "not_yet"


@dataclass(frozen=True)
class CompetencyDefinition:
    """One assessable skill: its area, method, and validity window."""

    competency_id: str
    title: str
    area: CompetencyArea
    method: AssessmentMethod
    validity_months: int


def validate_definition(definition: CompetencyDefinition) -> CompetencyDefinition:
    """Return a normalised definition; validity is one month to five years.

    Shorter than a month is a shift briefing, not a competency, and
    longer than five years outlives the procedures it certifies, so
    both ends are refused rather than quietly stored.
    """
    validation.require_int_range(
        definition.validity_months, "validity_months", minimum=1, maximum=60)
    return validation.cleaned_record(
        definition, competency_id=validation.require_identifier, title=validation.require_text)


@dataclass(frozen=True)
class StaffMember:
    """One person, linked to the operator name their work is audited under."""

    staff_id: str
    operator_name: str
    full_name: str
    job_title: str = ""
    active: bool = True


def validate_staff_member(member: StaffMember) -> StaffMember:
    """Return a normalised staff record; the operator link is mandatory.

    Without the operator name an authorisation check could never tie
    a competency back to the actor on a mutation, which is the whole
    point of keeping the record.
    """
    return validation.cleaned_record(
        member, staff_id=validation.require_identifier, operator_name=validation.require_text,
        full_name=validation.require_text, job_title=member.job_title.strip())


@dataclass(frozen=True)
class TrainingRecord(Noted):
    """One episode of teaching toward a competency, before assessment."""

    training_id: str
    staff_id: str
    competency_id: str
    trained_on: date
    trainer: str


def _subject_ids(staff_id: str, competency_id: str) -> tuple[str, str]:
    """Validated (staff, competency) pair both ledger records carry."""
    return (validation.require_identifier(staff_id, "staff_id"),
            validation.require_identifier(competency_id, "competency_id"))


def validate_training(record: TrainingRecord) -> TrainingRecord:
    """Return a normalised training record naming who taught it."""
    staff_id, competency_id = _subject_ids(record.staff_id, record.competency_id)
    return validation.cleaned_record(
        record, staff_id=staff_id, competency_id=competency_id,
        training_id=validation.require_identifier, trainer=validation.require_text)


@dataclass(frozen=True)
class CompetencyAssessment(Noted):
    """One assessor's verdict on one person for one competency."""

    assessment_id: str
    staff_id: str
    competency_id: str
    assessed_on: date
    assessor: str
    outcome: AssessmentOutcome
    evidence: str


def validate_assessment(assessment: CompetencyAssessment) -> CompetencyAssessment:
    """Return a normalised assessment; evidence is not optional.

    A bare "competent" with nothing behind it cannot be audited, so
    the observation notes, exam reference, or portfolio item the
    verdict rests on must be recorded with it, either way it went.
    """
    staff_id, competency_id = _subject_ids(assessment.staff_id, assessment.competency_id)
    return validation.cleaned_record(
        assessment, staff_id=staff_id, competency_id=competency_id,
        assessment_id=validation.require_identifier, assessor=validation.require_text,
        evidence=validation.require_text)


def renewal_due(definition: CompetencyDefinition, assessment: CompetencyAssessment) -> date:
    """Last day a competent assessment still counts; see module notes."""
    return add_months(assessment.assessed_on, definition.validity_months)


