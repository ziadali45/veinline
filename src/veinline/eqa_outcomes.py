"""EQA result outcome and performance summary records.

Split from veinline.eqa_store, which keeps the store and
re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass

from veinline.eqa import (
    BandCounts,
    EqaDistribution,
    EqaSample,
    ParticipantResult,
    PerformanceClass,
    PerformanceSummary,
    ScoredResult,
)
from veinline.failures import block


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
    counts: BandCounts
    participants: tuple[str, ...]
    unlinked_poor: int

    @property
    def scored_count(self) -> int:
        return self.counts.total

    @property
    def worst_classification(self) -> PerformanceClass | None:
        return self.counts.worst


def _refuse_status(distribution: EqaDistribution, consequence: str, code: str) -> None:
    block(f"distribution {distribution.distribution_id} is"
          f" {distribution.status.value}; {consequence}", code)


