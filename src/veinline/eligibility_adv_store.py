"""Persistence for advanced donor eligibility assessments.

A recorded assessment freezes the decision, the earliest and
reassess dates, the exact IRA score, and every finding beside the
catalogue version it was judged under, so a later policy edit never
rewrites what a donor was told. The donor must exist, the identifier
must be new, and the write carries actor and audit in one
transaction, as everywhere in this service.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.eligibility_adv import (
    AdvDecision,
    AdvDecisionKind,
    AdvInput,
    FindingKind,
    assess_adv,
)
from veinline.records import Noted
from veinline.repository import Repository
from veinline.validation import cleaned_record, require_identifier


@dataclass(frozen=True, kw_only=True)
class AssessmentRecord(Noted):
    """One recorded assessment; the IRA fraction is exact text."""

    assessment_id: str
    donor_id: str
    assessed_on: date
    decision: AdvDecisionKind
    eligible: bool
    permanent: bool
    earliest_eligible_on: date | None
    reassess_on: date | None
    ira_score: int
    ira_max_score: int
    ira_band: str
    ira_fraction: Fraction
    finding_codes: tuple[str, ...]
    catalogue_version: str
    actor: str


@dataclass(frozen=True, kw_only=True)
class FindingRecord:
    assessment_id: str
    code: str
    category: str
    kind: FindingKind
    anchor_on: date | None
    eligible_on: date | None
    detail: str


@dataclass(frozen=True)
class RecordedAssessment:
    record: AssessmentRecord
    decision: AdvDecision


class EligibilityAdvStore(Repository):
    """Advanced assessments over a shared store."""

    def record_assessment(self, assessment_id: str, donor_id: str, entry: AdvInput,
                          *, on: date, notes: str = "",
                          actor: str) -> RecordedAssessment:
        """Judge ``entry`` for ``donor_id`` on ``on`` and record it.

        A deferred decision is still a successful recording: the
        caller (CLI) turns it into exit 1 with the full payload. Only
        unusable input, an unknown donor, a duplicate identifier, or
        a blank actor refuse, and none of those writes anything.
        """
        with self._write(actor) as recorder:
            self._require_new("eligibility_adv_assessments", assessment_id.strip(),
                              "duplicate_assessment")
            donor = self._store.get_donor(donor_id.strip())
            decision = assess_adv(entry, on=on)
            record = cleaned_record(AssessmentRecord(
                assessment_id=assessment_id, donor_id=donor.donor_id, assessed_on=on,
                decision=decision.decision, eligible=decision.eligible,
                permanent=decision.permanent,
                earliest_eligible_on=decision.earliest_eligible_on,
                reassess_on=decision.reassess_on, ira_score=decision.ira.score,
                ira_max_score=decision.ira.max_score, ira_band=decision.ira.band,
                ira_fraction=decision.ira.score_fraction,
                finding_codes=decision.finding_codes,
                catalogue_version=decision.catalogue_version, actor=recorder,
                notes=notes), assessment_id=require_identifier,
                donor_id=require_identifier)
            self._insert("eligibility_adv_assessments", record)
            for finding in decision.findings:
                self._insert("eligibility_adv_findings", FindingRecord(
                    assessment_id=record.assessment_id, code=finding.code,
                    category=finding.category, kind=finding.kind,
                    anchor_on=finding.anchor_on, eligible_on=finding.eligible_on,
                    detail=finding.detail))
            codes = ",".join(decision.finding_codes) or "none"
            earliest = decision.earliest_eligible_on or decision.reassess_on
            self._audit_event(recorder, "eligibility_adv.assessed",
                              record.assessment_id,
                              f"{record.donor_id} {decision.decision.value} "
                              f"ira {decision.ira.score}/{decision.ira.max_score} "
                              f"findings {codes} next {earliest}")
        return RecordedAssessment(record, decision)

    def get_assessment(self, assessment_id: str) -> AssessmentRecord:
        return self._get("eligibility_adv_assessments", assessment_id.strip(),
                         "assessment_not_found", AssessmentRecord)

    def list_findings(self, assessment_id: str) -> tuple[FindingRecord, ...]:
        """Findings of one assessment, in the order they were judged."""
        self.get_assessment(assessment_id)
        return self._page("eligibility_adv_findings",
                          {"assessment_id": assessment_id.strip()}, "rowid",
                          FindingRecord, limit=1000, offset=0)

    def list_assessments(self, *, donor_id: str | None = None,
                         decision: AdvDecisionKind | None = None, limit: int = 100,
                         offset: int = 0) -> tuple[AssessmentRecord, ...]:
        return self._page("eligibility_adv_assessments",
                          {"donor_id": donor_id, "decision": decision},
                          "assessed_on, assessment_id", AssessmentRecord,
                          limit=limit, offset=offset)
