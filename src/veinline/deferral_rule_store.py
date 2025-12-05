"""Persistence for donor screenings judged by the deferral rules.

Recording a screening stores the answers exactly as given, the
catalogue version they were judged under, and one row per finding,
then derives a single deferral through the existing assessment
machinery: permanent findings record a permanent deferral, dated
temporary findings defer until the earliest eligible date, and
open-ended findings defer until the review date so the donor is
re-screened instead of silently cleared. No second deferral is
stacked when the donor is already deferred at least as long, or
already permanently deferred, mirroring recorded assessments.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from veinline.assessment_store import AssessmentStore
from veinline.deferral_rules import (
    CATALOGUE_VERSION,
    QUESTIONS,
    RULES,
    DeferralRule,
    ScreeningAnswers,
    ScreeningFinding,
    ScreeningOutcome,
    ScreeningQuestion,
    answers_from_payload,
    answers_payload,
    evaluate_screening,
    validate_answers,
)
from veinline.deferrals import DeferralKind, DonorDeferral
from veinline.donors import Donor
from veinline.records import Noted
from veinline.repository import Repository
from veinline.validation import require_identifier


@dataclass(frozen=True)
class ScreeningRecord(Noted):
    """The stored screening row; findings live in their own table."""

    screening_id: str
    donor_id: str
    screened_on: date
    catalogue_version: str
    answers_json: str
    eligible: bool
    permanent: bool
    earliest_eligible_on: date | None
    reassess_on: date | None
    deferral_id: str | None
    actor: str


@dataclass(frozen=True)
class RecordedScreening(Noted):
    """One screening reassembled: answers, outcome, derived deferral."""

    screening_id: str
    donor_id: str
    screened_on: date
    answers: ScreeningAnswers
    outcome: ScreeningOutcome
    deferral_id: str | None
    actor: str


class DeferralRuleStore(Repository):
    """Screenings and the rule catalogue, composing deferrals."""

    def questions(self) -> tuple[ScreeningQuestion, ...]:
        """The questionnaire, in the order it is asked."""
        return QUESTIONS

    def rules_catalogue(self) -> tuple[str, tuple[DeferralRule, ...]]:
        """Catalogue version plus every rule, for listing and audit."""
        return CATALOGUE_VERSION, RULES

    def record_screening(
        self, screening_id: str, donor_id: str, on: date, answers: ScreeningAnswers, *,
        actor: str, notes: str = "",
    ) -> RecordedScreening:
        """Screen, persist, and derive the deferral in one transaction.

        The derived deferral id is ``<screening_id>-deferral`` and its
        reason names the screening and every rule code that fired, so
        the deferral ledger explains itself without joining back.
        """
        with self._write(actor) as screener:
            require_identifier(screening_id, "screening_id")
            require_identifier(donor_id, "donor_id")
            donor = self._store.get_donor(donor_id)
            self._require_new("donor_screenings", screening_id, "duplicate_screening")
            cleaned = validate_answers(answers, on=on)
            outcome = evaluate_screening(cleaned, on=on)
            record = ScreeningRecord(
                screening_id, donor_id, on, outcome.catalogue_version,
                json.dumps(answers_payload(cleaned), sort_keys=True), outcome.eligible,
                outcome.permanent, outcome.earliest_eligible_on, outcome.reassess_on,
                None, screener, notes=notes.strip())
            self._insert("donor_screenings", record)
            for finding in outcome.findings:
                self._insert("screening_findings", finding, screening_id=screening_id)
            verdict = "eligible" if outcome.eligible else ",".join(outcome.rule_codes)
            self._audit_event(screener, "screening.record", screening_id, verdict)
            deferral_id = self._derive_deferral(record, outcome, donor, actor=screener)
            if deferral_id is not None:
                self._update("donor_screenings", screening_id, {"deferral_id": deferral_id})
            return self.get_screening(screening_id)

    def _derive_deferral(
        self, record: ScreeningRecord, outcome: ScreeningOutcome, donor: Donor, *, actor: str
    ) -> str | None:
        if outcome.eligible or donor.permanently_deferred:
            return None
        covered = (
            not outcome.permanent and donor.deferred_until is not None
            and outcome.reassess_on is not None and donor.deferred_until >= outcome.reassess_on
        )
        if covered:
            return None
        kind = DeferralKind.PERMANENT if outcome.permanent else DeferralKind.TEMPORARY
        reason = f"screening {record.screening_id}: {','.join(outcome.rule_codes)}"
        deferral = DonorDeferral(
            f"{record.screening_id}-deferral", record.donor_id, kind, reason,
            record.screened_on, actor, deferred_until=outcome.reassess_on)
        recorded = AssessmentStore(self._store).record_deferral(deferral, actor=actor)
        return recorded.deferral_id

    def get_screening(self, screening_id: str) -> RecordedScreening:
        record = self._get("donor_screenings", screening_id, "screening_not_found",
                           ScreeningRecord)
        return self._assemble(record)

    def screening_history(
        self, donor_id: str, limit: int = 100, offset: int = 0
    ) -> tuple[RecordedScreening, ...]:
        """A donor's screenings in screened order, findings attached."""
        self._store.get_donor(donor_id)
        records = self._page("donor_screenings", {"donor_id": donor_id},
                             "screened_on, screening_id", ScreeningRecord,
                             limit=limit, offset=offset)
        return tuple(self._assemble(record) for record in records)

    def _assemble(self, record: ScreeningRecord) -> RecordedScreening:
        # Rowid order is insertion order: the order findings fired in,
        # preserved even if a later catalogue would judge differently.
        findings = self._page("screening_findings", {"screening_id": record.screening_id},
                              "rowid", ScreeningFinding, limit=1000)
        outcome = ScreeningOutcome(
            record.screened_on, record.eligible, record.permanent,
            record.earliest_eligible_on, record.reassess_on, findings,
            record.catalogue_version)
        answers = answers_from_payload(json.loads(record.answers_json))
        return RecordedScreening(
            record.screening_id, record.donor_id, record.screened_on, answers, outcome,
            record.deferral_id, record.actor, notes=record.notes)
