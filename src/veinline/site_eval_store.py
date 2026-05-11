"""Persistence for donor session site evaluations.

An evaluation row freezes the venue measures, yield history, spend,
and thresholds exactly as recorded; scores, cost per donation, the
keep/relocate/drop recommendation, and any trial verdict are
derived live by ``veinline.site_eval.assess_site``, so stored rows
can never disagree with the arithmetic that judges them. Sites are
re-evaluated by recording a new evaluation, never by editing one:
the latest evaluation per site is its current standing. Every write
carries actor and audit in one transaction.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from veinline.failures import missing
from veinline.repository import Repository
from veinline.site_eval import (
    SiteAssessment,
    SiteEvaluation,
    SiteKind,
    assess_site,
    validate_evaluation,
)


class SiteEvalStore(Repository):
    """Site evaluations over a shared store."""

    def evaluate(self, evaluation: SiteEvaluation, *, at: datetime,
                 actor: str) -> SiteAssessment:
        """Record one evaluation, audited; duplicate ids refused."""
        with self._write(actor, at) as recorder:
            checked = validate_evaluation(
                replace(evaluation, recorded_at=at, actor=recorder))
            self._require_new("site_evaluations", checked.evaluation_id,
                              "duplicate_evaluation")
            result = assess_site(checked)
            self._insert("site_evaluations", checked)
            detail = (f"{checked.site_name} {checked.kind.value}"
                      f" sessions {checked.sessions_held}"
                      f" donations {checked.donations}"
                      f" score {result.scores.overall}"
                      f" weakest {result.scores.weakest_dimension}"
                      f" {result.scores.weakest_score}"
                      f" cost/donation {result.cost_per_donation_minor} minor"
                      f" recommendation {result.recommendation.value}"
                      f" reasons {','.join(result.reason_codes) or '-'}"
                      f" trial {result.trial_verdict or '-'}")
            self._audit_event(recorder, "site_eval.evaluate",
                              checked.evaluation_id, detail)
        return result

    def get_evaluation(self, evaluation_id: str) -> SiteAssessment:
        evaluation = self._get("site_evaluations", evaluation_id.strip(),
                               "evaluation_not_found", SiteEvaluation)
        return assess_site(evaluation)

    def latest_for_site(self, site_id: str) -> SiteAssessment:
        """A site's current standing: its newest evaluation."""
        rows = self._query_records(
            SiteEvaluation,
            "SELECT * FROM site_evaluations WHERE site_id = ?"
            " ORDER BY recorded_at DESC, evaluation_id DESC LIMIT 1",
            (site_id.strip(),))
        if not rows:
            missing(f"site {site_id.strip()} has no evaluation", "site_not_found")
        return assess_site(rows[0])

    def list_evaluations(self, *, kind: SiteKind | None = None,
                         limit: int = 100,
                         offset: int = 0) -> tuple[SiteAssessment, ...]:
        """Recorded evaluations oldest first, optionally by kind."""
        evaluations = self._page(
            "site_evaluations", {"kind": kind.value if kind else None},
            "recorded_at, evaluation_id", SiteEvaluation,
            limit=limit, offset=offset)
        return tuple(assess_site(item) for item in evaluations)
