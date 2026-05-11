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

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.failures import missing
from veinline.repository import Repository
from veinline.site_eval import (
    RankedSite,
    Recommendation,
    SiteAssessment,
    SiteEvaluation,
    SiteKind,
    assess_site,
    rank_sites,
    validate_evaluation,
)
from veinline.validation import exact_rate, validate_page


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

    def latest_per_site(self, *, kind: SiteKind | None = None
                        ) -> tuple[SiteAssessment, ...]:
        """Each site's newest evaluation, in site-id order.

        A kind filter judges the newest evaluation of that kind, so
        a site trialled then established appears under both.
        """
        evaluations = self._query_records(
            SiteEvaluation,
            "SELECT * FROM site_evaluations"
            + (" WHERE kind = ?" if kind else "")
            + " ORDER BY recorded_at DESC, evaluation_id DESC",
            (kind.value,) if kind else ())
        newest: dict[str, SiteAssessment] = {}
        for evaluation in evaluations:
            newest.setdefault(evaluation.site_id, assess_site(evaluation))
        return tuple(newest[site_id] for site_id in sorted(newest))

    def ranking(self, *, kind: SiteKind | None = None, limit: int = 100,
                offset: int = 0) -> tuple[RankedSite, ...]:
        """Ranked latest evaluations; paging slices after ranking,
        so rank numbers stay global rather than restarting per page."""
        validate_page(limit, offset)
        return rank_sites(self.latest_per_site(kind=kind))[offset:offset + limit]

    def summary(self, *, kind: SiteKind | None = None, limit: int = 100,
                offset: int = 0) -> SiteSummary:
        """Aggregate the ranked page of sites; paging bounds it."""
        ranked = self.ranking(kind=kind, limit=limit, offset=offset)
        judged = [item.assessment for item in ranked]
        donations = sum(item.evaluation.donations for item in judged)
        usable = sum(item.evaluation.usable_units for item in judged)
        cost = sum(item.evaluation.total_cost_minor for item in judged)
        return SiteSummary(
            ranked=ranked,
            keep_sites=sum(1 for item in judged
                           if item.recommendation is Recommendation.KEEP),
            relocate_sites=sum(1 for item in judged
                               if item.recommendation is Recommendation.RELOCATE),
            drop_sites=tuple(item.evaluation.site_id for item in judged
                             if item.drop_recommended),
            trial_sites=sum(1 for item in judged
                            if item.evaluation.kind is SiteKind.TRIAL),
            total_sessions=sum(item.evaluation.sessions_held for item in judged),
            total_attendees=sum(item.evaluation.attendees for item in judged),
            total_donations=donations, total_usable_units=usable,
            total_cost_minor=cost,
            cost_per_donation_minor=exact_rate(cost, donations),
            cost_per_usable_minor=exact_rate(cost, usable),
            mean_overall_score=(sum((item.scores.overall for item in judged),
                                    Fraction(0)) / len(judged) if judged else None),
            best_site=ranked[0].assessment.evaluation.site_id if ranked else None,
            worst_site=ranked[-1].assessment.evaluation.site_id if ranked else None)


@dataclass(frozen=True)
class SiteSummary:
    """Aggregate standing across sites' latest evaluations."""

    ranked: tuple[RankedSite, ...]
    keep_sites: int
    relocate_sites: int
    drop_sites: tuple[str, ...]
    trial_sites: int
    total_sessions: int
    total_attendees: int
    total_donations: int
    total_usable_units: int
    total_cost_minor: int
    cost_per_donation_minor: Fraction | None
    cost_per_usable_minor: Fraction | None
    mean_overall_score: Fraction | None
    best_site: str | None
    worst_site: str | None

    @property
    def drop_recommended(self) -> bool:
        return bool(self.drop_sites)
