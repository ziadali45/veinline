"""Accreditation and standards compliance.

A standard is a catalogue of clauses issued by an accrediting body;
each clause carries its reference in that standard (``4.2.1``), the
clause group it is scored under, and a requirement level. Evidence
records hang off clauses and go stale on their expiry date, so
readiness is judged on current evidence, never on a folder that was
complete once. An assessment cycle judges every clause of a standard
once -- conforming, observation, minor or major -- and compliance is
an exact fraction per clause group, pooled for the whole standard.
Nonconforming findings carry corrective actions whose deadline is
fixed by severity, so an overdue action is a date comparison, not an
opinion. This is the external-standard counterpart of the internal
clinical audit cycles and quality CAPA records.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline import validation
from veinline.failures import reject
from veinline.quality import CAPA_TRANSITIONS, CapaStatus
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
    return replace(
        standard,
        standard_id=validation.require_identifier(standard.standard_id, "standard_id"),
        title=validation.require_text(standard.title, "title"),
        body=validation.require_text(standard.body, "body"),
        version=validation.require_text(standard.version, "version"))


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
    return replace(
        clause,
        clause_id=validation.require_identifier(clause.clause_id, "clause_id"),
        standard_id=validation.require_identifier(clause.standard_id, "standard_id"),
        clause_ref=ref,
        clause_group=validation.require_identifier(clause.clause_group, "clause_group"),
        title=validation.require_text(clause.title, "title"),
        requirement=validation.require_text(clause.requirement, "requirement"))


@dataclass(frozen=True)
class Evidence:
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
    notes: str = ""

    def is_current_on(self, on: date) -> bool:
        """Collected by ``on`` and not yet expired on it (expiry inclusive)."""
        return self.collected_on <= on and (self.expires_on is None or on <= self.expires_on)

    def is_expired_on(self, on: date) -> bool:
        return self.expires_on is not None and on > self.expires_on


def validate_evidence(evidence: Evidence) -> Evidence:
    """Normalise evidence, refusing expiry before it was collected."""
    if evidence.expires_on is not None and evidence.expires_on < evidence.collected_on:
        reject("expires_on must not precede collected_on", "evidence_expiry_inverted")
    return replace(
        evidence,
        evidence_id=validation.require_identifier(evidence.evidence_id, "evidence_id"),
        clause_id=validation.require_identifier(evidence.clause_id, "clause_id"),
        title=validation.require_text(evidence.title, "title"),
        reference=validation.require_text(evidence.reference, "reference"),
        collected_by=validation.require_text(evidence.collected_by, "collected_by"),
        notes=evidence.notes.strip())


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
        validation.ensure_transition(self.status, target, ASSESSMENT_TRANSITIONS,
                                     entity="assessment")
        return replace(self, status=target)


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
    return replace(
        assessment,
        assessment_id=validation.require_identifier(assessment.assessment_id, "assessment_id"),
        standard_id=validation.require_identifier(assessment.standard_id, "standard_id"),
        assessor=validation.require_text(assessment.assessor, "assessor"),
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
    return replace(
        finding,
        finding_id=validation.require_identifier(finding.finding_id, "finding_id"),
        assessment_id=validation.require_identifier(finding.assessment_id, "assessment_id"),
        clause_id=validation.require_identifier(finding.clause_id, "clause_id"),
        description=finding.description.strip(),
        evidence_id=validation.require_optional_identifier(finding.evidence_id, "evidence_id"))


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
        validation.ensure_transition(self.status, target, CAPA_TRANSITIONS,
                                     entity="accreditation_action")
        return replace(self, status=target)

    def is_overdue_on(self, on: date) -> bool:
        return self.status in (CapaStatus.PLANNED, CapaStatus.IN_PROGRESS) \
            and self.due_date < on

    def days_overdue_on(self, on: date) -> int:
        """Whole days past due on ``on``; zero when not overdue."""
        return (on - self.due_date).days if self.is_overdue_on(on) else 0


def validate_action(action: CorrectiveAction, finding: Finding) -> CorrectiveAction:
    """Normalise an action; its due date is the finding's deadline."""
    expected = finding.due_on
    if expected is None:
        reject("a conforming finding needs no corrective action", "finding_conforming")
    if action.due_date != expected:
        reject(f"action for a {finding.outcome.value} finding raised {finding.raised_on}"
               f" is due {expected}, not {action.due_date}", "action_deadline_mismatch")
    return replace(
        action,
        action_id=validation.require_identifier(action.action_id, "action_id"),
        finding_id=validation.require_identifier(action.finding_id, "finding_id"),
        description=validation.require_text(action.description, "description"),
        owner=validation.require_text(action.owner, "owner"))


@dataclass(frozen=True)
class GroupScore:
    """Exact compliance for one clause group of an assessment."""

    clause_group: str
    assessed: int
    conforming: int
    observations: int
    minor: int
    major: int

    @property
    def score(self) -> Fraction | None:
        """Conforming share (observations conform), exact; None unassessed."""
        if not self.assessed:
            return None
        return Fraction(self.conforming + self.observations, self.assessed)


@dataclass(frozen=True)
class ComplianceScore:
    """Whole-standard score pooled over clauses, groups kept beside it.

    Pooling keeps a two-clause group from weighing as much as a
    forty-clause one; the per-group fractions stay visible so the
    weak group is never averaged away.
    """

    standard_id: str
    assessment_id: str | None
    groups: tuple[GroupScore, ...]

    @property
    def assessed(self) -> int:
        return sum(group.assessed for group in self.groups)

    @property
    def overall(self) -> Fraction | None:
        if not self.assessed:
            return None
        conforming = sum(group.conforming + group.observations for group in self.groups)
        return Fraction(conforming, self.assessed)

    @property
    def major(self) -> int:
        return sum(group.major for group in self.groups)

    @property
    def minor(self) -> int:
        return sum(group.minor for group in self.groups)

    @property
    def observations(self) -> int:
        return sum(group.observations for group in self.groups)

    @property
    def weakest_group(self) -> str | None:
        """Lowest-scoring assessed group; ties break by group name."""
        scored = [(group.score, group.clause_group) for group in self.groups
                  if group.score is not None]
        return min(scored)[1] if scored else None


def compliance_score(standard_id: str, clauses: tuple[Clause, ...],
                     findings: tuple[Finding, ...],
                     *, assessment_id: str | None = None) -> ComplianceScore:
    """Score findings by the clause group of the clause each judged.

    Every clause group of the standard appears, assessed or not, so
    an unvisited group reads as unassessed rather than vanishing.
    A clause judged twice, or a finding for a clause outside the
    standard, is refused instead of double-counted.
    """
    by_clause = {clause.clause_id: clause for clause in clauses}
    judged: set[str] = set()
    counts: dict[str, dict[FindingOutcome, int]] = {}
    for clause in clauses:
        counts.setdefault(clause.clause_group, dict.fromkeys(FindingOutcome, 0))
    for finding in findings:
        judged_clause = by_clause.get(finding.clause_id)
        if judged_clause is None:
            reject(f"finding {finding.finding_id} judges clause {finding.clause_id},"
                   f" which is not in {standard_id}", "finding_clause_outside_standard")
        if finding.clause_id in judged:
            reject(f"clause {finding.clause_id} is judged twice in one assessment",
                   "clause_judged_twice")
        judged.add(finding.clause_id)
        counts[judged_clause.clause_group][finding.outcome] += 1
    groups = tuple(GroupScore(
        group, sum(tally.values()), tally[FindingOutcome.CONFORMING],
        tally[FindingOutcome.OBSERVATION], tally[FindingOutcome.MINOR],
        tally[FindingOutcome.MAJOR]) for group, tally in sorted(counts.items()))
    return ComplianceScore(standard_id, assessment_id, groups)


@dataclass(frozen=True)
class Readiness:
    """Whether a standard would survive an assessor arriving on a date.

    Blockers are stable codes with the clause or action named:
    mandatory clauses without current evidence, open major findings,
    and overdue corrective actions. Recommended and advisory gaps
    lower evidence coverage without blocking, which is what their
    requirement level means.
    """

    standard_id: str
    as_of: date
    clauses: int
    mandatory_clauses: int
    clauses_with_current_evidence: int
    mandatory_with_current_evidence: int
    missing_evidence: tuple[str, ...]
    expired_evidence: tuple[str, ...]
    score: ComplianceScore
    overdue_actions: tuple[str, ...]
    blockers: tuple[str, ...]

    @property
    def ready(self) -> bool:
        return not self.blockers

    @property
    def evidence_coverage(self) -> Fraction | None:
        if not self.clauses:
            return None
        return Fraction(self.clauses_with_current_evidence, self.clauses)

    @property
    def mandatory_coverage(self) -> Fraction | None:
        if not self.mandatory_clauses:
            return None
        return Fraction(self.mandatory_with_current_evidence, self.mandatory_clauses)


def readiness(standard: Standard, clauses: tuple[Clause, ...],
              evidence: tuple[Evidence, ...], findings: tuple[Finding, ...],
              actions: tuple[CorrectiveAction, ...], *, as_of: date,
              assessment_id: str | None = None) -> Readiness:
    """Judge readiness from evidence currency, findings and deadlines.

    ``findings`` are the latest assessment's judgements and
    ``actions`` every corrective action raised under the standard,
    so an overdue answer from an older cycle still blocks. A major
    finding blocks until a verified action answers it; done but
    unverified is not yet proof the nonconformity is gone.
    """
    by_clause: dict[str, list[Evidence]] = {}
    for item in evidence:
        by_clause.setdefault(item.clause_id, []).append(item)
    missing: list[str] = []
    expired: list[str] = []
    current = mandatory_current = 0
    for clause in clauses:
        items = by_clause.get(clause.clause_id, [])
        if any(item.is_current_on(as_of) for item in items):
            current += 1
            mandatory_current += clause.is_mandatory
        elif any(item.is_expired_on(as_of) for item in items):
            expired.append(clause.clause_ref)
        else:
            missing.append(clause.clause_ref)
    blockers: list[str] = []
    if not clauses:
        blockers.append("no_clauses")
    if not standard.is_current_on(as_of):
        blockers.append("standard_not_current")
    refs = {clause.clause_id: clause.clause_ref for clause in clauses}
    for clause in clauses:
        if clause.is_mandatory and clause.clause_ref in missing:
            blockers.append(f"missing_evidence:{clause.clause_ref}")
        if clause.is_mandatory and clause.clause_ref in expired:
            blockers.append(f"expired_evidence:{clause.clause_ref}")
    verified = {action.finding_id for action in actions
                if action.status is CapaStatus.VERIFIED}
    for finding in findings:
        if finding.outcome is FindingOutcome.MAJOR \
                and finding.finding_id not in verified:
            blockers.append(f"open_major_finding:{refs.get(finding.clause_id, finding.clause_id)}")
    overdue = tuple(sorted(action.action_id for action in actions
                           if action.is_overdue_on(as_of)))
    blockers += [f"overdue_action:{action_id}" for action_id in overdue]
    return Readiness(
        standard.standard_id, as_of, len(clauses),
        sum(clause.is_mandatory for clause in clauses), current, mandatory_current,
        tuple(missing), tuple(expired),
        compliance_score(standard.standard_id, clauses, findings,
                         assessment_id=assessment_id),
        overdue, tuple(blockers))
