"""EQA scoring, performance summaries, and corrective actions.

Schemes, distributions, samples, and results live in
veinline.eqa_records and are re-exported here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from veinline.eqa_records import (
    DISTRIBUTION_TRANSITIONS,
    MAX_DISTRIBUTIONS_PER_YEAR,
    DistributionStatus,
    EqaDiscipline,
    EqaDistribution,
    EqaSample,
    EqaScheme,
    ParticipantResult,
    _require_positive_sd,
    validate_distribution,
    validate_result,
    validate_sample,
    validate_scheme,
)
from veinline.failures import reject
from veinline.lab_qc import require_qc_decimal
from veinline.records import Noted
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_identifier,
    require_optional_identifier,
    require_text,
)

__all__ = [
    "CONSECUTIVE_UNSATISFACTORY",
    "DISTRIBUTION_TRANSITIONS",
    "MAX_DISTRIBUTIONS_PER_YEAR",
    "PERSISTENT_POOR_IN_WINDOW",
    "PERSISTENT_WINDOW",
    "QUESTIONABLE_LIMIT",
    "RECENT_THREE",
    "SATISFACTORY_LIMIT",
    "BandCounts",
    "CorrectiveActionLink",
    "DistributionStatus",
    "EqaDiscipline",
    "EqaDistribution",
    "EqaSample",
    "EqaScheme",
    "ParticipantResult",
    "PerformanceClass",
    "PerformanceSummary",
    "ScoredResult",
    "band_counts",
    "classify_z",
    "eqa_z_score",
    "performance_by_analyte",
    "persistent_reasons",
    "score_result",
    "summarise_performance",
    "validate_distribution",
    "validate_link",
    "validate_result",
    "validate_sample",
    "validate_scheme",
]

# Classification band edges in SD units; both edges belong to the
# better band (exactly 2 is satisfactory, exactly 3 questionable).
SATISFACTORY_LIMIT = 2
QUESTIONABLE_LIMIT = 3

class PerformanceClass(ParseableEnum):
    SATISFACTORY = "satisfactory"
    QUESTIONABLE = "questionable"
    UNSATISFACTORY = "unsatisfactory"

    @property
    def rank(self) -> int:
        return _CLASS_RANKS[self]

    @property
    def is_poor(self) -> bool:
        """Questionable or worse: the bands that demand an answer."""
        return self is not PerformanceClass.SATISFACTORY


_CLASS_RANKS = {PerformanceClass.SATISFACTORY: 0, PerformanceClass.QUESTIONABLE: 1,
                PerformanceClass.UNSATISFACTORY: 2}




@dataclass(frozen=True)
class BandCounts:
    """How many scored results fall in each proficiency band."""

    satisfactory: int = 0
    questionable: int = 0
    unsatisfactory: int = 0

    @property
    def total(self) -> int:
        return self.satisfactory + self.questionable + self.unsatisfactory

    @property
    def poor(self) -> int:
        return self.questionable + self.unsatisfactory

    @property
    def worst(self) -> PerformanceClass | None:
        """Worst band present; None when nothing is scored yet."""
        if self.unsatisfactory:
            return PerformanceClass.UNSATISFACTORY
        if self.questionable:
            return PerformanceClass.QUESTIONABLE
        return PerformanceClass.SATISFACTORY if self.total else None


def eqa_z_score(value: Decimal, assigned_value: Decimal, assigned_sd: Decimal) -> Fraction:
    """Exact z of ``value`` against the assigned value and SD."""
    checked_sd = _require_positive_sd(assigned_sd)
    return (Fraction(require_qc_decimal(value, "value"))
            - Fraction(require_qc_decimal(assigned_value, "assigned_value"))) \
        / Fraction(checked_sd)


def classify_z(z: Fraction) -> PerformanceClass:
    """Proficiency band for an exact z; band edges take the better band."""
    magnitude = abs(z)
    if magnitude <= SATISFACTORY_LIMIT:
        return PerformanceClass.SATISFACTORY
    if magnitude <= QUESTIONABLE_LIMIT:
        return PerformanceClass.QUESTIONABLE
    return PerformanceClass.UNSATISFACTORY


@dataclass(frozen=True)
class ScoredResult:
    """A participant result scored against its sample's assigned value.

    ``bias`` is result minus assigned value in the analyte's unit;
    ``bias_percent`` is that bias as a percentage of the assigned
    value, ``None`` when the assigned value is zero.
    """

    result: ParticipantResult
    sample: EqaSample
    z: Fraction
    classification: PerformanceClass
    bias: Fraction
    bias_percent: Fraction | None


def score_result(result: ParticipantResult, sample: EqaSample) -> ScoredResult | None:
    """Score ``result``; ``None`` while the sample is unassigned."""
    if result.sample_id != sample.sample_id \
            or result.distribution_id != sample.distribution_id:
        reject(f"result {result.result_id} does not belong to sample {sample.sample_id}",
               "result_sample_mismatch")
    if sample.assigned_value is None or sample.assigned_sd is None:
        return None
    z = eqa_z_score(result.value, sample.assigned_value, sample.assigned_sd)
    bias = Fraction(result.value) - Fraction(sample.assigned_value)
    bias_percent = None if sample.assigned_value == 0 \
        else bias / Fraction(sample.assigned_value) * 100
    return ScoredResult(result, sample, z, classify_z(z), bias, bias_percent)


@dataclass(frozen=True)
class CorrectiveActionLink(Noted):
    """A poor result answered through the quality system.

    The link itself carries no lifecycle: the nonconformance/CAPA
    record it points at owns investigation, actions, and verified
    closure. At least one of the two must be named.
    """

    link_id: str
    result_id: str
    reason: str
    nonconformance_id: str | None = None
    capa_id: str | None = None


def validate_link(link: CorrectiveActionLink) -> CorrectiveActionLink:
    if link.nonconformance_id is None and link.capa_id is None:
        reject("link a nonconformance, a CAPA action, or both", "corrective_link_empty")
    return cleaned_record(link, link_id=require_identifier, result_id=require_identifier,
                          reason=require_text,
                          nonconformance_id=require_optional_identifier,
                          capa_id=require_optional_identifier)


# Persistent poor performance windows, in scored results for one
# analyte in reported order. The tail decides: a poor streak that a
# later satisfactory result has already broken is history, not a
# current standing, though it stays visible in the counts.
PERSISTENT_WINDOW = 5
PERSISTENT_POOR_IN_WINDOW = 3
CONSECUTIVE_UNSATISFACTORY = 2
RECENT_THREE = 3


def persistent_reasons(scored: Sequence[ScoredResult]) -> tuple[str, ...]:
    """Why one analyte's recent scored results are persistently poor.

    Rules, all on the recent tail in reported order: the last two
    both unsatisfactory; at least two unsatisfactory among the last
    three; the last three all questionable-or-worse on the same side
    of the assigned value (a sustained bias, not scatter); or at
    least three questionable-or-worse among the last five.
    """
    ordered = _in_reported_order(scored)
    classes = [entry.classification for entry in ordered]
    reasons: list[str] = []
    if len(classes) >= CONSECUTIVE_UNSATISFACTORY and all(
            entry is PerformanceClass.UNSATISFACTORY for entry in classes[-2:]):
        reasons.append("two_consecutive_unsatisfactory")
    recent_unsatisfactory = sum(entry is PerformanceClass.UNSATISFACTORY
                                for entry in classes[-RECENT_THREE:])
    if recent_unsatisfactory >= CONSECUTIVE_UNSATISFACTORY:
        reasons.append("unsatisfactory_two_of_last_three")
    tail_z = [entry.z for entry in ordered[-RECENT_THREE:]]
    if len(tail_z) == RECENT_THREE and (all(z > SATISFACTORY_LIMIT for z in tail_z)
                             or all(z < -SATISFACTORY_LIMIT for z in tail_z)):
        reasons.append("three_consecutive_poor_same_side")
    window = classes[-PERSISTENT_WINDOW:]
    if sum(entry.is_poor for entry in window) >= PERSISTENT_POOR_IN_WINDOW:
        reasons.append("repeated_questionable_or_worse")
    return tuple(reasons)


def _in_reported_order(scored: Sequence[ScoredResult]) -> list[ScoredResult]:
    return sorted(scored, key=lambda entry: (entry.result.reported_at, entry.result.result_id))


@dataclass(frozen=True)
class PerformanceSummary:
    """Cumulative standing for one participant, overall or per analyte.

    Rates and z aggregates are exact fractions; with no scored
    results they are ``None`` rather than a fabricated zero, and
    ``latest_classification`` is the most recent scored result's band.
    ``persistent_reasons`` is only judged within one analyte, so an
    overall summary (``analyte is None``) never claims it: poor
    results scattered across analytes are counted, not conflated.
    """

    participant_id: str
    analyte: str | None
    counts: BandCounts
    satisfactory_rate: Fraction | None
    mean_z: Fraction | None
    mean_abs_z: Fraction | None
    max_abs_z: Fraction | None
    latest_classification: PerformanceClass | None
    persistent_reasons: tuple[str, ...] = ()

    @property
    def count(self) -> int:
        return self.counts.total

    @property
    def poor(self) -> int:
        return self.counts.poor

    @property
    def persistent_poor(self) -> bool:
        return bool(self.persistent_reasons)

    @property
    def worst_classification(self) -> PerformanceClass | None:
        return self.counts.worst


def band_counts(scored: Sequence[ScoredResult]) -> BandCounts:
    """Band tally of ``scored``; every result lands in exactly one band."""
    tally = {band: sum(entry.classification is band for entry in scored)
             for band in PerformanceClass}
    return BandCounts(tally[PerformanceClass.SATISFACTORY],
                      tally[PerformanceClass.QUESTIONABLE],
                      tally[PerformanceClass.UNSATISFACTORY])


def summarise_performance(participant_id: str, analyte: str | None,
                          scored: Sequence[ScoredResult]) -> PerformanceSummary:
    """Cumulative summary of ``scored`` (one participant; analyte if given)."""
    ordered = _in_reported_order(scored)
    counts = band_counts(ordered)
    total = len(ordered)
    zs = [entry.z for entry in ordered]
    return PerformanceSummary(
        participant_id=participant_id, analyte=analyte, counts=counts,
        satisfactory_rate=Fraction(counts.satisfactory, total) if total else None,
        mean_z=sum(zs, Fraction(0)) / total if total else None,
        mean_abs_z=sum((abs(z) for z in zs), Fraction(0)) / total if total else None,
        max_abs_z=max((abs(z) for z in zs), default=None),
        latest_classification=ordered[-1].classification if ordered else None,
        persistent_reasons=persistent_reasons(ordered) if analyte is not None else ())


def performance_by_analyte(scored: Sequence[ScoredResult]) -> dict[str, PerformanceSummary]:
    """Per-analyte summaries for one participant's scored results."""
    participants = {entry.result.participant_id for entry in scored}
    if len(participants) > 1:
        reject("per-analyte performance is judged for one participant at a time",
               "mixed_participants")
    grouped: dict[str, list[ScoredResult]] = {}
    for entry in scored:
        grouped.setdefault(entry.sample.analyte, []).append(entry)
    participant = next(iter(participants), "")
    return {analyte: summarise_performance(participant, analyte, entries)
            for analyte, entries in sorted(grouped.items())}
