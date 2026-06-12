"""Accreditation standards, clauses, evidence, findings, actions.

Split from veinline.accreditation, which keeps compliance scoring
and readiness and re-exports these names."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from veinline import validation
from veinline.failures import reject
from veinline.quality import CAPA_TRANSITIONS, CapaStatus
from veinline.records import Noted
from veinline.timeutil import require_aware

_CLAUSE_REF = re.compile(r"^[A-Za-z0-9]+(\.[A-Za-z0-9]+)*$")


class RequirementLevel(validation.ParseableEnum):
    """How hard a clause binds: mandatory blocks readiness, the rest advise."""

    MANDATORY = "mandatory"
    RECOMMENDED = "recommended"
    ADVISORY = "advisory"

    @classmethod
    def parse(cls, text: str) -> RequirementLevel:
        return validation.parse_enum(cls, text, field="requirement_level")


class EvidenceKind(validation.ParseableEnum):
    DOCUMENT = "document"
    RECORD = "record"
    OBSERVATION = "observation"
    INTERVIEW = "interview"
    MEASUREMENT = "measurement"

    @classmethod
    def parse(cls, text: str) -> EvidenceKind:
        return validation.parse_enum(cls, text, field="evidence_kind")


@dataclass(frozen=True)
class Standard:
    """One issued standard the service is accredited against."""

    standard_id: str
    title: str
    body: str
    version: str
    effective_on: date
    review_due_on: date

    def is_current_on(self, on: date) -> bool:
        """In force on ``on``: effective already, review not yet due."""
        return self.effective_on <= on <= self.review_due_on


def validate_standard(standard: Standard) -> Standard:
    """Return a normalised standard, refusing an incoherent issue window."""
    if standard.review_due_on <= standard.effective_on:
        reject("review_due_on must fall after effective_on", "standard_window_inverted")
    return validation.cleaned_record(standard, standard_id=validation.require_identifier,
            title=validation.require_text, body=validation.require_text,
            version=validation.require_text)


@dataclass(frozen=True)
class Clause:
    """One numbered requirement of a standard, scored under its group."""

    clause_id: str
    standard_id: str
    clause_ref: str
    clause_group: str
    title: str
    requirement_level: RequirementLevel
    requirement: str

    @property
    def is_mandatory(self) -> bool:
        return self.requirement_level is RequirementLevel.MANDATORY


def validate_clause(clause: Clause) -> Clause:
    """Normalise a clause; its ref must read like a standard's numbering."""
    ref = clause.clause_ref.strip()
    if not _CLAUSE_REF.match(ref):
        reject(f"clause_ref {clause.clause_ref!r} is not a dotted clause reference",
               "invalid_clause_ref")
    return validation.cleaned_record(clause, clause_id=validation.require_identifier,
            standard_id=validation.require_identifier, clause_ref=ref,
            clause_group=validation.require_identifier, title=validation.require_text,
            requirement=validation.require_text)


@dataclass(frozen=True)
class Evidence(Noted):
    """One item of evidence for a clause, current until it expires.

    ``reference`` points at the controlled document, record set or
    observation note itself; this record is the accreditation index
    entry, not a copy of the evidence. Evidence with no expiry (a
    constitution, a licence) stays current until superseded by a
    newer item for the same clause.
    """

    evidence_id: str
    clause_id: str
    kind: EvidenceKind
    title: str
    reference: str
    collected_on: date
    collected_by: str
    expires_on: date | None = None

    def is_current_on(self, on: date) -> bool:
        """Collected by ``on`` and not yet expired on it (expiry inclusive)."""
        return self.collected_on <= on and (self.expires_on is None or on <= self.expires_on)

    def is_expired_on(self, on: date) -> bool:
        return self.expires_on is not None and on > self.expires_on


def validate_evidence(evidence: Evidence) -> Evidence:
    """Normalise evidence, refusing expiry before it was collected."""
    if evidence.expires_on is not None and evidence.expires_on < evidence.collected_on:
        reject("expires_on must not precede collected_on", "evidence_expiry_inverted")
    return validation.cleaned_record(evidence, evidence_id=validation.require_identifier,
            clause_id=validation.require_identifier, title=validation.require_text,
            reference=validation.require_text, collected_by=validation.require_text)


class AssessmentStatus(validation.ParseableEnum):
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    CLOSED = "closed"

    @classmethod
    def parse(cls, text: str) -> AssessmentStatus:
        return validation.parse_enum(cls, text, field="assessment_status")


# Findings land only while an assessment runs, and a closed cycle is
# history: the next accreditation visit is a new cycle, so scores and
# deadlines from a closed cycle never quietly move.
ASSESSMENT_TRANSITIONS: dict[AssessmentStatus, frozenset[AssessmentStatus]] = {
    AssessmentStatus.PLANNED: frozenset({AssessmentStatus.IN_PROGRESS}),
    AssessmentStatus.IN_PROGRESS: frozenset({AssessmentStatus.CLOSED}),
    AssessmentStatus.CLOSED: frozenset(),
}


@dataclass(frozen=True)
class Assessment:
    """One assessment cycle against one standard, by one assessor."""

    assessment_id: str
    standard_id: str
    assessor: str
    scheduled_on: date
    status: AssessmentStatus = AssessmentStatus.PLANNED
    conclusion: str = ""
    closed_at: datetime | None = None

    @property
    def is_closed(self) -> bool:
        return self.status is AssessmentStatus.CLOSED

    def transition_to(self, target: AssessmentStatus) -> Assessment:
        return validation.transitioned(self, target, ASSESSMENT_TRANSITIONS,
                                       entity="assessment")


def validate_assessment(assessment: Assessment) -> Assessment:
    """Normalise a cycle; closure needs its moment and conclusion."""
    if assessment.is_closed:
        if assessment.closed_at is None:
            reject("a closed assessment records when it closed", "closed_at_required")
        require_aware(assessment.closed_at, message="closed_at must carry a timezone")
        if not assessment.conclusion.strip():
            reject("a closed assessment records its conclusion", "conclusion_required")
    elif assessment.closed_at is not None:
        reject("only a closed assessment carries closed_at", "closed_at_on_open_assessment")
    return validation.cleaned_record(assessment, assessment_id=validation.require_identifier,
            standard_id=validation.require_identifier, assessor=validation.require_text,
            conclusion=assessment.conclusion.strip())


class FindingOutcome(validation.ParseableEnum):
    """One clause judged: conforming, or a finding by severity.

    An observation is an improvement opportunity on a conforming
    clause, so it scores as conforming; minor and major findings are
    nonconformities and score against the clause group.
    """

    CONFORMING = "conforming"
    OBSERVATION = "observation"
    MINOR = "minor"
    MAJOR = "major"

    @classmethod
    def parse(cls, text: str) -> FindingOutcome:
        return validation.parse_enum(cls, text, field="finding_outcome")

    @property
    def is_nonconforming(self) -> bool:
        return self in (FindingOutcome.MINOR, FindingOutcome.MAJOR)

    @property
    def needs_action(self) -> bool:
        return self is not FindingOutcome.CONFORMING


# Corrective-action deadline in calendar days from the finding date,
# fixed by severity: a major nonconformity is answered inside a
# month, a minor inside a quarter, an observation inside two.
ACTION_DEADLINE_DAYS = {FindingOutcome.MAJOR: 30, FindingOutcome.MINOR: 90,
                        FindingOutcome.OBSERVATION: 180}


def action_deadline(outcome: FindingOutcome, raised_on: date) -> date:
    """Exact due date for answering a finding of this severity."""
    days = ACTION_DEADLINE_DAYS.get(outcome)
    if days is None:
        reject("a conforming finding needs no corrective action", "finding_conforming")
    return raised_on + timedelta(days=days)


@dataclass(frozen=True)
class Finding:
    """One clause judged in one assessment, with what was seen."""

    finding_id: str
    assessment_id: str
    clause_id: str
    outcome: FindingOutcome
    raised_on: date
    description: str = ""
    evidence_id: str | None = None

    @property
    def due_on(self) -> date | None:
        """Corrective deadline, or None when the clause conformed."""
        if not self.outcome.needs_action:
            return None
        return action_deadline(self.outcome, self.raised_on)


def validate_finding(finding: Finding) -> Finding:
    """Normalise a finding; a nonconformity must say what was wrong."""
    if finding.outcome.needs_action and not finding.description.strip():
        reject("a nonconforming finding describes what was found",
               "finding_description_required")
    return validation.cleaned_record(finding, finding_id=validation.require_identifier,
            assessment_id=validation.require_identifier, clause_id=validation.require_identifier,
            description=finding.description.strip(),
            evidence_id=validation.require_optional_identifier)


@dataclass(frozen=True)
class CorrectiveAction:
    """The answer to one finding, due on its severity deadline.

    Status reuses the quality CAPA lifecycle (planned, in progress,
    done, verified): done meets the deadline, verified is the later
    check that the fix held, so only planned/in-progress actions can
    be overdue.
    """

    action_id: str
    finding_id: str
    description: str
    owner: str
    due_date: date
    status: CapaStatus = CapaStatus.PLANNED

    def transition_to(self, target: CapaStatus) -> CorrectiveAction:
        return validation.transitioned(self, target, CAPA_TRANSITIONS,
                                       entity="accreditation_action")

    def is_overdue_on(self, on: date) -> bool:
        return self.status in (CapaStatus.PLANNED, CapaStatus.IN_PROGRESS) \
            and self.due_date < on

    def days_overdue_on(self, on: date) -> int:
        """Whole days past due on ``on``; zero when not overdue."""
        return (on - self.due_date).days if self.is_overdue_on(on) else 0


def validate_action(action: CorrectiveAction, finding: Finding) -> CorrectiveAction:
    """Normalise an action; its due date is the finding's deadline."""
    expected = action_deadline(finding.outcome, finding.raised_on)
    if action.due_date != expected:
        reject(f"action for a {finding.outcome.value} finding raised {finding.raised_on}"
               f" is due {expected}, not {action.due_date}", "action_deadline_mismatch")
    return validation.cleaned_record(action, action_id=validation.require_identifier,
            finding_id=validation.require_identifier, description=validation.require_text,
            owner=validation.require_text)


