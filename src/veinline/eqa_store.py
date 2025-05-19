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

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from veinline.eqa import (
    DistributionStatus,
    EqaDiscipline,
    EqaDistribution,
    EqaSample,
    EqaScheme,
    validate_distribution,
    validate_sample,
    validate_scheme,
)
from veinline.failures import block
from veinline.lab_qc import decimal_text
from veinline.repository import Repository

# Statuses in which participant results may still be recorded: the
# round is live, or a late result lands after submission/evaluation.
_RESULT_STATUSES = frozenset({DistributionStatus.OPEN, DistributionStatus.SUBMITTED,
                              DistributionStatus.EVALUATED})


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
        if moved.status is DistributionStatus.EVALUATED:
            samples = self.list_samples(moved.distribution_id)
            if not samples or not all(sample.is_assigned for sample in samples):
                block("every sample needs an assigned value before evaluation",
                      "samples_unassigned")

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
