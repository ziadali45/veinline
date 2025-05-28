"""External quality assessment (EQA / proficiency testing).

An external provider enrols the service in a scheme and periodically
issues a distribution: blind samples whose assigned values are only
revealed when the round is evaluated. The laboratory measures each
sample as it would a patient sample, submits its participant result,
and is scored against the assigned value with the scheme's standard
deviation for proficiency assessment::

    z = (participant result - assigned value) / assigned SD

Numbers are exact, as in internal QC: assigned values, SDs, and
results are ``Decimal`` and the z-score is the exact ``Fraction``
those decimals define, so a result sitting exactly on the |z| = 2 or
|z| = 3 boundary is classified by arithmetic, not float luck.
Classification follows the usual proficiency-testing bands:
|z| <= 2 satisfactory, 2 < |z| <= 3 questionable, |z| > 3
unsatisfactory. A questionable or unsatisfactory result is expected
to be answered through the quality system, so poor results can be
linked to a nonconformance and/or CAPA action (see
``veinline.quality``); cumulative performance across distributions,
including persistent poor performance, is summarised here too.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

from veinline.failures import reject
from veinline.lab_qc import require_qc_decimal
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    ensure_transition,
    parse_enum,
    require_identifier,
    require_optional_identifier,
    require_text,
)

# Classification band edges in SD units; both edges belong to the
# better band (exactly 2 is satisfactory, exactly 3 questionable).
SATISFACTORY_LIMIT = 2
QUESTIONABLE_LIMIT = 3
MAX_DISTRIBUTIONS_PER_YEAR = 52


class EqaDiscipline(ParseableEnum):
    BLOOD_GROUPING = "blood_grouping"
    INFECTIOUS_SCREENING = "infectious_screening"
    HAEMATOLOGY = "haematology"
    COAGULATION = "coagulation"
    COMPONENT_QUALITY = "component_quality"

    @classmethod
    def parse(cls, text: str) -> EqaDiscipline:
        return parse_enum(cls, text, field="discipline")


@dataclass(frozen=True)
class EqaScheme:
    """Enrolment with one external provider for one discipline."""

    scheme_id: str
    name: str
    provider: str
    discipline: EqaDiscipline
    distributions_per_year: int
    enrolled_on: date
    notes: str = ""


def validate_scheme(scheme: EqaScheme) -> EqaScheme:
    if not 1 <= scheme.distributions_per_year <= MAX_DISTRIBUTIONS_PER_YEAR:
        reject("distributions_per_year must be between 1 and "
               f"{MAX_DISTRIBUTIONS_PER_YEAR}", "distributions_per_year_out_of_range")
    return replace(scheme, scheme_id=require_identifier(scheme.scheme_id, "scheme_id"),
                   name=require_text(scheme.name, "name"),
                   provider=require_text(scheme.provider, "provider"),
                   notes=scheme.notes.strip())


class DistributionStatus(ParseableEnum):
    PLANNED = "planned"
    OPEN = "open"
    SUBMITTED = "submitted"
    EVALUATED = "evaluated"
    CLOSED = "closed"
    CANCELLED = "cancelled"

    @classmethod
    def parse(cls, text: str) -> DistributionStatus:
        return parse_enum(cls, text, field="distribution_status")


# A round is planned, opened when the samples arrive, submitted once
# results go back to the provider, evaluated when assigned values
# land, and closed after review. Cancelling is only possible before
# submission: once results are with the provider the round happened,
# however unwelcome its scores turn out to be.
DISTRIBUTION_TRANSITIONS: dict[DistributionStatus, frozenset[DistributionStatus]] = {
    DistributionStatus.PLANNED: frozenset(
        {DistributionStatus.OPEN, DistributionStatus.CANCELLED}),
    DistributionStatus.OPEN: frozenset(
        {DistributionStatus.SUBMITTED, DistributionStatus.CANCELLED}),
    DistributionStatus.SUBMITTED: frozenset({DistributionStatus.EVALUATED}),
    DistributionStatus.EVALUATED: frozenset({DistributionStatus.CLOSED}),
    DistributionStatus.CLOSED: frozenset(),
    DistributionStatus.CANCELLED: frozenset(),
}


@dataclass(frozen=True)
class EqaDistribution:
    """One round of a scheme: samples issued, a closing date to meet."""

    distribution_id: str
    scheme_id: str
    reference: str
    issued_on: date
    closes_on: date
    status: DistributionStatus = DistributionStatus.PLANNED
    notes: str = ""

    def transition_to(self, target: DistributionStatus) -> EqaDistribution:
        ensure_transition(self.status, target, DISTRIBUTION_TRANSITIONS,
                          entity="distribution")
        return replace(self, status=target)

    def is_overdue(self, on: date) -> bool:
        """Still unsubmitted past the provider's closing date."""
        return self.status in (DistributionStatus.PLANNED, DistributionStatus.OPEN) \
            and self.closes_on < on


def validate_distribution(distribution: EqaDistribution) -> EqaDistribution:
    if distribution.closes_on < distribution.issued_on:
        reject("closes_on cannot be before issued_on", "closes_before_issued")
    return replace(distribution,
                   distribution_id=require_identifier(distribution.distribution_id,
                                                      "distribution_id"),
                   scheme_id=require_identifier(distribution.scheme_id, "scheme_id"),
                   reference=require_text(distribution.reference, "reference"),
                   notes=distribution.notes.strip())


@dataclass(frozen=True)
class EqaSample:
    """One blind sample in a distribution, for one analyte.

    ``assigned_value``/``assigned_sd`` are the provider's consensus
    or reference value and the SD for proficiency assessment; both
    stay ``None`` until evaluation reveals them, and are then always
    recorded together.
    """

    sample_id: str
    distribution_id: str
    analyte: str
    unit: str
    assigned_value: Decimal | None = None
    assigned_sd: Decimal | None = None
    notes: str = ""

    @property
    def is_assigned(self) -> bool:
        return self.assigned_value is not None


def validate_sample(sample: EqaSample) -> EqaSample:
    if (sample.assigned_value is None) != (sample.assigned_sd is None):
        reject("assigned value and assigned SD are recorded together or not at all",
               "assigned_pair_incomplete")
    assigned = sd = None
    if sample.assigned_value is not None and sample.assigned_sd is not None:
        assigned = require_qc_decimal(sample.assigned_value, "assigned_value")
        sd = _require_positive_sd(sample.assigned_sd)
    return replace(sample, sample_id=require_identifier(sample.sample_id, "sample_id"),
                   distribution_id=require_identifier(sample.distribution_id,
                                                      "distribution_id"),
                   analyte=require_identifier(sample.analyte, "analyte"),
                   unit=require_text(sample.unit, "unit"),
                   assigned_value=assigned, assigned_sd=sd, notes=sample.notes.strip())


@dataclass(frozen=True)
class ParticipantResult:
    """One participant's measured value for one sample."""

    result_id: str
    distribution_id: str
    sample_id: str
    participant_id: str
    value: Decimal
    method: str
    reported_at: datetime
    reported_by: str
    notes: str = ""


def validate_result(result: ParticipantResult) -> ParticipantResult:
    require_aware(result.reported_at, message="reported_at must carry a timezone")
    return replace(result, result_id=require_identifier(result.result_id, "result_id"),
                   distribution_id=require_identifier(result.distribution_id,
                                                      "distribution_id"),
                   sample_id=require_identifier(result.sample_id, "sample_id"),
                   participant_id=require_identifier(result.participant_id, "participant_id"),
                   value=require_qc_decimal(result.value, "value"),
                   method=require_text(result.method, "method"),
                   reported_by=require_text(result.reported_by, "reported_by"),
                   notes=result.notes.strip())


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


def _require_positive_sd(assigned_sd: Decimal) -> Decimal:
    checked = require_qc_decimal(assigned_sd, "assigned_sd")
    if checked <= 0:
        reject("assigned_sd must be positive; a zero SD scores nothing",
               "assigned_sd_not_positive")
    return checked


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
class CorrectiveActionLink:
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
    notes: str = ""


def validate_link(link: CorrectiveActionLink) -> CorrectiveActionLink:
    if link.nonconformance_id is None and link.capa_id is None:
        reject("link a nonconformance, a CAPA action, or both", "corrective_link_empty")
    return replace(link, link_id=require_identifier(link.link_id, "link_id"),
                   result_id=require_identifier(link.result_id, "result_id"),
                   reason=require_text(link.reason, "reason"),
                   nonconformance_id=require_optional_identifier(link.nonconformance_id,
                                                                 "nonconformance_id"),
                   capa_id=require_optional_identifier(link.capa_id, "capa_id"),
                   notes=link.notes.strip())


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
