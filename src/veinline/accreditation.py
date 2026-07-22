"""Accreditation compliance scoring and readiness.

Standards, clauses, evidence, assessments, findings, and corrective
actions live in veinline.accreditation_records and are re-exported
here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.accreditation_records import (
    ACTION_DEADLINE_DAYS,
    ASSESSMENT_TRANSITIONS,
    Assessment,
    AssessmentStatus,
    Clause,
    CorrectiveAction,
    Evidence,
    EvidenceKind,
    Finding,
    FindingOutcome,
    RequirementLevel,
    Standard,
    action_deadline,
    validate_action,
    validate_assessment,
    validate_clause,
    validate_evidence,
    validate_finding,
    validate_standard,
)
from veinline.failures import reject
from veinline.quality import CapaStatus

__all__ = [
    "ACTION_DEADLINE_DAYS",
    "ASSESSMENT_TRANSITIONS",
    "Assessment",
    "AssessmentStatus",
    "Clause",
    "ComplianceScore",
    "CorrectiveAction",
    "Evidence",
    "EvidenceKind",
    "Finding",
    "FindingOutcome",
    "GroupScore",
    "Readiness",
    "RequirementLevel",
    "Standard",
    "action_deadline",
    "compliance_score",
    "readiness",
    "validate_action",
    "validate_assessment",
    "validate_clause",
    "validate_evidence",
    "validate_finding",
    "validate_standard",
]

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
    counts = {clause.clause_group: dict.fromkeys(FindingOutcome, 0) for clause in clauses}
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
    blockers += [f"{'missing' if clause.clause_ref in missing else 'expired'}"
                 f"_evidence:{clause.clause_ref}" for clause in clauses
                 if clause.is_mandatory
                 and clause.clause_ref in missing + expired]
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
