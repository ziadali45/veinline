"""Persistence for external quality assessment.

Every mutation is one transaction with its audit row, actor required.
Scores are never stored: a result's z and classification are derived
from the sample's assigned value each time they are read, so they
cannot disagree with the domain rules. Lifecycle guards live here
against stored state -- a round cannot be submitted with nothing
measured, evaluated before every sample is assigned, or closed while
a questionable/unsatisfactory result still has no corrective-action
link into the quality system.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from veinline.eqa import (
    CorrectiveActionLink,
    DistributionStatus,
    EqaDiscipline,
    EqaDistribution,
    EqaSample,
    EqaScheme,
    ParticipantResult,
    PerformanceClass,
    PerformanceSummary,
    ScoredResult,
    performance_by_analyte,
    score_result,
    summarise_performance,
    validate_distribution,
    validate_link,
    validate_result,
    validate_sample,
    validate_scheme,
)
from veinline.failures import block, missing, reject
from veinline.lab_qc import decimal_text
from veinline.records import from_row
from veinline.repository import Repository

# Statuses in which participant results may still be recorded: the
# round is live, or a late result lands after submission/evaluation.
_RESULT_STATUSES = frozenset({DistributionStatus.OPEN, DistributionStatus.SUBMITTED,
                              DistributionStatus.EVALUATED})


@dataclass(frozen=True)
class ResultOutcome:
    """A recorded result with its sample and score, if assigned yet."""

    result: ParticipantResult
    sample: EqaSample
    scored: ScoredResult | None


@dataclass(frozen=True)
class ParticipantPerformance:
    """One participant's cumulative standing across distributions."""

    participant_id: str
    overall: PerformanceSummary
    by_analyte: dict[str, PerformanceSummary]
    scored: tuple[ScoredResult, ...]
    unlinked_poor: tuple[ScoredResult, ...]

    @property
    def persistent_analytes(self) -> tuple[str, ...]:
        return tuple(analyte for analyte, summary in self.by_analyte.items()
                     if summary.persistent_poor)


@dataclass(frozen=True)
class DistributionSummary:
    """One round at a glance: samples, results, bands, open answers."""

    distribution: EqaDistribution
    sample_count: int
    assigned_count: int
    result_count: int
    scored_count: int
    satisfactory: int
    questionable: int
    unsatisfactory: int
    participants: tuple[str, ...]
    unlinked_poor: int

    @property
    def worst_classification(self) -> PerformanceClass | None:
        if self.unsatisfactory:
            return PerformanceClass.UNSATISFACTORY
        if self.questionable:
            return PerformanceClass.QUESTIONABLE
        return PerformanceClass.SATISFACTORY if self.scored_count else None


class EqaStore(Repository):
    """Schemes, distributions, samples, results, corrective links."""

    def add_scheme(self, scheme: EqaScheme, *, actor: str) -> EqaScheme:
        checked = validate_scheme(scheme)
        with self._write(actor) as registrar:
            self._require_new("eqa_schemes", checked.scheme_id, "duplicate_scheme")
            self._insert("eqa_schemes", checked)
            detail = f"{checked.provider} {checked.discipline.value}: {checked.name}"
            self._audit_event(registrar, "eqa_scheme.add", checked.scheme_id, detail)
        return self.get_scheme(checked.scheme_id)

    def get_scheme(self, scheme_id: str) -> EqaScheme:
        return self._get("eqa_schemes", scheme_id, "scheme_not_found", EqaScheme)

    def list_schemes(self, *, discipline: EqaDiscipline | None = None,
                     limit: int = 100, offset: int = 0) -> tuple[EqaScheme, ...]:
        return self._page("eqa_schemes", {"discipline": discipline},
                          "discipline, scheme_id", EqaScheme, limit=limit, offset=offset)

    def add_distribution(self, distribution: EqaDistribution, *,
                         actor: str) -> EqaDistribution:
        checked = validate_distribution(distribution)
        if checked.status is not DistributionStatus.PLANNED:
            block("a new distribution starts planned", "distribution_must_start_planned")
        with self._write(actor) as registrar:
            self.get_scheme(checked.scheme_id)
            self._require_new("eqa_distributions", checked.distribution_id,
                              "duplicate_distribution")
            if self._exists("SELECT 1 FROM eqa_distributions"
                            " WHERE scheme_id = ? AND reference = ?",
                            (checked.scheme_id, checked.reference)):
                block(f"scheme {checked.scheme_id} already has reference"
                      f" {checked.reference}", "duplicate_distribution_reference")
            self._insert("eqa_distributions", checked)
            detail = f"{checked.scheme_id} {checked.reference} closes {checked.closes_on}"
            self._audit_event(registrar, "eqa_distribution.add",
                              checked.distribution_id, detail)
        return self.get_distribution(checked.distribution_id)

    def get_distribution(self, distribution_id: str) -> EqaDistribution:
        return self._get("eqa_distributions", distribution_id, "distribution_not_found",
                         EqaDistribution)

    def list_distributions(self, *, scheme_id: str | None = None,
                           status: DistributionStatus | None = None,
                           limit: int = 100, offset: int = 0) -> tuple[EqaDistribution, ...]:
        if scheme_id is not None:
            self.get_scheme(scheme_id)
        filters: dict[str, object] = {"scheme_id": scheme_id, "status": status}
        return self._page("eqa_distributions", filters, "issued_on, distribution_id",
                          EqaDistribution, limit=limit, offset=offset)

    def transition_distribution(self, distribution_id: str, target: DistributionStatus,
                                *, actor: str, at: datetime) -> EqaDistribution:
        with self._write(actor, at) as mover:
            moved = self.get_distribution(distribution_id).transition_to(target)
            self._guard_transition(moved)
            self._update("eqa_distributions", distribution_id, {"status": target.value})
            self._audit_event(mover, f"eqa_distribution.{target.value}",
                              distribution_id, moved.reference)
        return self.get_distribution(distribution_id)

    def _guard_transition(self, moved: EqaDistribution) -> None:
        """State guards beyond the transition table, against stored rows."""
        if moved.status is DistributionStatus.SUBMITTED:
            if not self.list_samples(moved.distribution_id):
                block("a distribution with no samples cannot be submitted",
                      "distribution_has_no_samples")
            if not self.list_results(distribution_id=moved.distribution_id):
                block("a distribution with no results cannot be submitted",
                      "distribution_has_no_results")
        elif moved.status is DistributionStatus.EVALUATED:
            samples = self.list_samples(moved.distribution_id)
            if not samples or not all(sample.is_assigned for sample in samples):
                block("every sample needs an assigned value before evaluation",
                      "samples_unassigned")
        elif moved.status is DistributionStatus.CLOSED:
            unlinked = self._unlinked_poor(distribution_id=moved.distribution_id)
            if unlinked:
                block(f"{len(unlinked)} questionable/unsatisfactory result(s) still"
                      " need a corrective-action link", "poor_results_unlinked")

    def add_sample(self, sample: EqaSample, *, actor: str) -> EqaSample:
        checked = validate_sample(sample)
        if checked.is_assigned:
            block("samples start blind; record assigned values at evaluation",
                  "sample_must_start_unassigned")
        with self._write(actor) as registrar:
            distribution = self.get_distribution(checked.distribution_id)
            if distribution.status not in (DistributionStatus.PLANNED,
                                           DistributionStatus.OPEN):
                block(f"distribution {distribution.distribution_id} is"
                      f" {distribution.status.value}; samples are fixed",
                      "distribution_not_accepting_samples")
            self._require_new("eqa_samples", checked.sample_id, "duplicate_sample")
            self._insert("eqa_samples", checked)
            detail = f"{checked.distribution_id} {checked.analyte} {checked.unit}"
            self._audit_event(registrar, "eqa_sample.add", checked.sample_id, detail)
        return self.get_sample(checked.sample_id)

    def get_sample(self, sample_id: str) -> EqaSample:
        return self._get("eqa_samples", sample_id, "sample_not_found", EqaSample)

    def list_samples(self, distribution_id: str, *, limit: int = 100,
                     offset: int = 0) -> tuple[EqaSample, ...]:
        self.get_distribution(distribution_id)
        return self._page("eqa_samples", {"distribution_id": distribution_id},
                          "analyte, sample_id", EqaSample, limit=limit, offset=offset)

    def assign_sample(self, sample_id: str, assigned_value: Decimal, assigned_sd: Decimal,
                      *, actor: str, at: datetime) -> EqaSample:
        """Record the provider's assigned value/SD for one sample.

        Only once results are submitted (or the round is evaluated,
        for a sample assigned late): revealing assigned values while
        the round is still open would unblind it. An assigned sample
        is never silently re-assigned.
        """
        with self._write(actor, at) as assigner:
            current = self.get_sample(sample_id)
            distribution = self.get_distribution(current.distribution_id)
            if distribution.status not in (DistributionStatus.SUBMITTED,
                                           DistributionStatus.EVALUATED):
                block(f"distribution {distribution.distribution_id} is"
                      f" {distribution.status.value}; assigned values land"
                      " after submission", "distribution_not_submitted")
            if current.is_assigned:
                block(f"sample {sample_id} already has an assigned value",
                      "sample_already_assigned")
            checked = validate_sample(replace(current, assigned_value=assigned_value,
                                              assigned_sd=assigned_sd))
            self._update("eqa_samples", sample_id, {
                "assigned_value": decimal_text(assigned_value),
                "assigned_sd": decimal_text(assigned_sd)})
            detail = (f"{checked.analyte} assigned {decimal_text(assigned_value)}"
                      f" sd {decimal_text(assigned_sd)} {checked.unit}")
            self._audit_event(assigner, "eqa_sample.assign", sample_id, detail)
        return self.get_sample(sample_id)

    def record_result(self, result: ParticipantResult, *, actor: str) -> ResultOutcome:
        checked = validate_result(result)
        with self._write(actor, checked.reported_at) as recorder:
            distribution = self.get_distribution(checked.distribution_id)
            sample = self.get_sample(checked.sample_id)
            if sample.distribution_id != checked.distribution_id:
                reject(f"sample {checked.sample_id} is not in distribution"
                       f" {checked.distribution_id}", "result_sample_mismatch")
            if distribution.status not in _RESULT_STATUSES:
                block(f"distribution {distribution.distribution_id} is"
                      f" {distribution.status.value}; results are not accepted",
                      "distribution_not_accepting_results")
            if checked.reported_at.date() < distribution.issued_on:
                reject("a result cannot be reported before the distribution was issued",
                       "result_before_issued")
            self._require_new("eqa_results", checked.result_id, "duplicate_result")
            if self._exists("SELECT 1 FROM eqa_results"
                            " WHERE sample_id = ? AND participant_id = ?",
                            (checked.sample_id, checked.participant_id)):
                block(f"participant {checked.participant_id} already has a result"
                      f" for sample {checked.sample_id}", "duplicate_participant_result")
            self._insert("eqa_results", checked, value=decimal_text(checked.value))
            scored = score_result(checked, sample)
            detail = (f"{checked.participant_id} {sample.analyte}"
                      f" {decimal_text(checked.value)} {sample.unit}")
            detail += f" z {scored.z} {scored.classification.value}" if scored \
                else " unassigned"
            self._audit_event(recorder, "eqa_result.record", checked.result_id, detail)
        stored = self.get_result(checked.result_id)
        return ResultOutcome(stored, sample, score_result(stored, sample))

    def get_result(self, result_id: str) -> ParticipantResult:
        return self._get("eqa_results", result_id, "result_not_found", ParticipantResult)

    def list_results(self, *, distribution_id: str | None = None,
                     participant_id: str | None = None, analyte: str | None = None,
                     limit: int = 100, offset: int = 0) -> tuple[ParticipantResult, ...]:
        if distribution_id is not None:
            self.get_distribution(distribution_id)
        if analyte is None:
            filters: dict[str, object] = {"distribution_id": distribution_id,
                                          "participant_id": participant_id}
            return self._page("eqa_results", filters, "reported_at, result_id",
                              ParticipantResult, limit=limit, offset=offset)
        rows = self._query(
            "SELECT eqa_results.* FROM eqa_results"
            " JOIN eqa_samples ON eqa_samples.sample_id = eqa_results.sample_id"
            " WHERE eqa_samples.analyte = ?"
            " AND (? IS NULL OR eqa_results.distribution_id = ?)"
            " AND (? IS NULL OR eqa_results.participant_id = ?)"
            " ORDER BY eqa_results.reported_at, eqa_results.result_id LIMIT ? OFFSET ?",
            (analyte, distribution_id, distribution_id, participant_id, participant_id,
             limit, offset))
        return tuple(from_row(ParticipantResult, row) for row in rows)

    def scored_results(self, *, participant_id: str | None = None,
                       analyte: str | None = None,
                       distribution_id: str | None = None) -> tuple[ScoredResult, ...]:
        """Assigned results scored, in reported order; unassigned skipped."""
        results = self.list_results(distribution_id=distribution_id,
                                    participant_id=participant_id, analyte=analyte,
                                    limit=1000)
        scored = [score_result(result, self.get_sample(result.sample_id))
                  for result in results]
        return tuple(entry for entry in scored if entry is not None)

    def link_corrective_action(self, link: CorrectiveActionLink, *,
                               actor: str) -> CorrectiveActionLink:
        """Answer one poor result through the quality system.

        Only a questionable/unsatisfactory result can be linked --
        linking a satisfactory one would pad the quality record --
        and the nonconformance/CAPA named must already exist.
        """
        checked = validate_link(link)
        with self._write(actor) as linker:
            result = self.get_result(checked.result_id)
            scored = score_result(result, self.get_sample(result.sample_id))
            if scored is None or not scored.classification.is_poor:
                block(f"result {checked.result_id} is not questionable or"
                      " unsatisfactory", "corrective_link_requires_poor_result")
            if checked.nonconformance_id is not None and not self._exists(
                    "SELECT 1 FROM nonconformances WHERE nonconformance_id = ?",
                    (checked.nonconformance_id,)):
                missing(f"nonconformance {checked.nonconformance_id} not found",
                        "nonconformance_not_found")
            if checked.capa_id is not None and not self._exists(
                    "SELECT 1 FROM capa_actions WHERE capa_id = ?", (checked.capa_id,)):
                missing(f"CAPA action {checked.capa_id} not found", "capa_action_not_found")
            self._require_new("eqa_corrective_links", checked.link_id, "duplicate_link")
            if self._exists("SELECT 1 FROM eqa_corrective_links WHERE result_id = ?"
                            " AND nonconformance_id IS ? AND capa_id IS ?",
                            (checked.result_id, checked.nonconformance_id, checked.capa_id)):
                block(f"result {checked.result_id} is already linked that way",
                      "duplicate_corrective_link")
            self._insert("eqa_corrective_links", checked)
            target = checked.nonconformance_id or checked.capa_id
            detail = f"{checked.result_id} {scored.classification.value} -> {target}"
            self._audit_event(linker, "eqa_link.add", checked.link_id, detail)
        return self.get_link(checked.link_id)

    def get_link(self, link_id: str) -> CorrectiveActionLink:
        return self._get("eqa_corrective_links", link_id, "link_not_found",
                         CorrectiveActionLink)

    def list_links(self, *, result_id: str | None = None, limit: int = 100,
                   offset: int = 0) -> tuple[CorrectiveActionLink, ...]:
        if result_id is not None:
            self.get_result(result_id)
        return self._page("eqa_corrective_links", {"result_id": result_id},
                          "link_id", CorrectiveActionLink, limit=limit, offset=offset)

    def _unlinked_poor(self, *, participant_id: str | None = None,
                       distribution_id: str | None = None) -> tuple[ScoredResult, ...]:
        linked = {link.result_id for link in self.list_links(limit=1000)}
        return tuple(entry for entry in self.scored_results(
            participant_id=participant_id, distribution_id=distribution_id)
            if entry.classification.is_poor and entry.result.result_id not in linked)

    def performance(self, participant_id: str, *,
                    analyte: str | None = None) -> ParticipantPerformance:
        """Cumulative standing; ``analyte`` narrows scored/unlinked lists."""
        scored = self.scored_results(participant_id=participant_id, analyte=analyte)
        by_analyte = performance_by_analyte(
            self.scored_results(participant_id=participant_id))
        return ParticipantPerformance(
            participant_id=participant_id,
            overall=summarise_performance(participant_id, analyte, scored),
            by_analyte=by_analyte, scored=scored,
            unlinked_poor=self._unlinked_poor(participant_id=participant_id))

    def distribution_summary(self, distribution_id: str) -> DistributionSummary:
        distribution = self.get_distribution(distribution_id)
        samples = self.list_samples(distribution_id, limit=1000)
        results = self.list_results(distribution_id=distribution_id, limit=1000)
        scored = self.scored_results(distribution_id=distribution_id)
        counts = {band: sum(entry.classification is band for entry in scored)
                  for band in PerformanceClass}
        return DistributionSummary(
            distribution=distribution, sample_count=len(samples),
            assigned_count=sum(sample.is_assigned for sample in samples),
            result_count=len(results), scored_count=len(scored),
            satisfactory=counts[PerformanceClass.SATISFACTORY],
            questionable=counts[PerformanceClass.QUESTIONABLE],
            unsatisfactory=counts[PerformanceClass.UNSATISFACTORY],
            participants=tuple(sorted({result.participant_id for result in results})),
            unlinked_poor=len(self._unlinked_poor(distribution_id=distribution_id)))
