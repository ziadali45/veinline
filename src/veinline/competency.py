"""Staff training and competency: who may do what, and until when.

A competency definition names a skill in one operational area, how it
is assessed, and how many months a competent assessment stays valid.
Staff records link a person to the operator (audit actor) name they
work under, training records ledger the teaching, and assessments
record an assessor's verdict with its evidence. Competency is never
stored as a flag on the staff row: standing is derived from the
latest assessment on or before the date in question, so an expired
assessment stops authorising work by itself and history stays intact
when somebody is reassessed.

Renewal arithmetic is calendar months, clamped at month end: assessed
on 31 January with one month's validity, renewal falls due on
28 February (29th in a leap year). The due date is the last day the
assessment still counts, matching how equipment due dates are read;
the day after, the holder is expired until reassessed.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date

from veinline.failures import reject
from veinline.validation import (
    ParseableEnum,
    require_identifier,
    require_int_range,
    require_text,
)


class CompetencyArea(ParseableEnum):
    COLLECTION = "collection"
    TESTING = "testing"
    COMPONENTS = "components"
    INVENTORY = "inventory"
    DISPATCH = "dispatch"
    CLINICAL = "clinical"


class AssessmentMethod(ParseableEnum):
    OBSERVATION = "observation"
    EXAMINATION = "examination"
    SIMULATION = "simulation"
    PORTFOLIO = "portfolio"


class AssessmentOutcome(ParseableEnum):
    COMPETENT = "competent"
    NOT_YET = "not_yet"


def add_months(day: date, months: int) -> date:
    """``day`` shifted by whole calendar months, clamped at month end."""
    if months < 0:
        reject("months to add must not be negative", "invalid_months")
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    last_day = monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last_day))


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
    require_int_range(definition.validity_months, "validity_months", minimum=1, maximum=60)
    return replace(definition,
        competency_id=require_identifier(definition.competency_id, "competency_id"),
        title=require_text(definition.title, "title"))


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
    return replace(member,
        staff_id=require_identifier(member.staff_id, "staff_id"),
        operator_name=require_text(member.operator_name, "operator_name"),
        full_name=require_text(member.full_name, "full_name"),
        job_title=member.job_title.strip())


@dataclass(frozen=True)
class TrainingRecord:
    """One episode of teaching toward a competency, before assessment."""

    training_id: str
    staff_id: str
    competency_id: str
    trained_on: date
    trainer: str
    notes: str = ""


def validate_training(record: TrainingRecord) -> TrainingRecord:
    """Return a normalised training record naming who taught it."""
    return replace(record,
        training_id=require_identifier(record.training_id, "training_id"),
        staff_id=require_identifier(record.staff_id, "staff_id"),
        competency_id=require_identifier(record.competency_id, "competency_id"),
        trainer=require_text(record.trainer, "trainer"),
        notes=record.notes.strip())


@dataclass(frozen=True)
class CompetencyAssessment:
    """One assessor's verdict on one person for one competency."""

    assessment_id: str
    staff_id: str
    competency_id: str
    assessed_on: date
    assessor: str
    outcome: AssessmentOutcome
    evidence: str
    notes: str = ""


def validate_assessment(assessment: CompetencyAssessment) -> CompetencyAssessment:
    """Return a normalised assessment; evidence is not optional.

    A bare "competent" with nothing behind it cannot be audited, so
    the observation notes, exam reference, or portfolio item the
    verdict rests on must be recorded with it, either way it went.
    """
    return replace(assessment,
        assessment_id=require_identifier(assessment.assessment_id, "assessment_id"),
        staff_id=require_identifier(assessment.staff_id, "staff_id"),
        competency_id=require_identifier(assessment.competency_id, "competency_id"),
        assessor=require_text(assessment.assessor, "assessor"),
        evidence=require_text(assessment.evidence, "evidence"),
        notes=assessment.notes.strip())


def renewal_due(definition: CompetencyDefinition, assessment: CompetencyAssessment) -> date:
    """Last day a competent assessment still counts; see module notes."""
    return add_months(assessment.assessed_on, definition.validity_months)
