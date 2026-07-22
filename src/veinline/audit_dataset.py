"""National audit validation, funnel limits, and benchmarking.

Indicators and submissions live in
veinline.audit_dataset_submission and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from fractions import Fraction

from veinline import validation
from veinline.audit_dataset_submission import (
    CASE_DEFINITIONS,
    COMPLETENESS_THRESHOLD,
    FIELD_WEIGHTS,
    MAX_CASES,
    MAX_EXCLUDED_SHARE,
    MAX_PERIOD_DAYS,
    REQUIRED_FIELDS,
    AuditDatasetSubmission,
    AuditIndicator,
    CaseDefinition,
    DatasetField,
    FieldCompleteness,
    completeness_score,
    validate_submission,
)
from veinline.failures import reject

__all__ = [
    "CASE_DEFINITIONS",
    "COMPLETENESS_THRESHOLD",
    "FIELD_WEIGHTS",
    "LATE_SUBMISSION_DAYS",
    "MAX_CASES",
    "MAX_EXCLUDED_SHARE",
    "MAX_PERIOD_DAYS",
    "REQUIRED_FIELDS",
    "AuditDatasetSubmission",
    "AuditIndicator",
    "Benchmark",
    "CaseDefinition",
    "DatasetField",
    "FieldCompleteness",
    "FunnelLimits",
    "OutlierFlag",
    "PeerRate",
    "ValidationReport",
    "benchmark",
    "classify_outlier",
    "completeness_score",
    "funnel_limits",
    "peer_eligible",
    "validate_submission",
    "validation_report",
]

LATE_SUBMISSION_DAYS = 90

@dataclass(frozen=True)
class ValidationReport:
    """Completeness verdict on one return; issues are stable codes."""

    submission_id: str
    completeness: Fraction | None
    missing_fields: tuple[str, ...]
    issues: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return not self.issues


def validation_report(submission: AuditDatasetSubmission,
                      fields: tuple[FieldCompleteness, ...]) -> ValidationReport:
    """Flag an incomplete return without refusing to store it."""
    score = completeness_score(fields)
    missing = tuple(item.field_name for item in fields
                    if item.present_count < item.expected_count)
    issues: list[str] = []
    if score is None:
        issues.append("no_eligible_cases")
    elif score < COMPLETENESS_THRESHOLD:
        issues.append("completeness_below_threshold")
    if not submission.denominator:
        issues.append("denominator_zero")
    elif submission.denominator < submission.definition.minimum_denominator:
        issues.append("denominator_below_minimum")
    if submission.eligible_cases and Fraction(
            submission.excluded_cases, submission.eligible_cases) > MAX_EXCLUDED_SHARE:
        issues.append("excluded_share_high")
    if (submission.submitted_at.date() - submission.period_end).days > LATE_SUBMISSION_DAYS:
        issues.append("submitted_late")
    return ValidationReport(submission.submission_id, score, missing, tuple(issues))


class OutlierFlag(validation.ParseableEnum):
    WITHIN = "within"
    ALERT = "alert"
    OUTLIER = "outlier"


@dataclass(frozen=True)
class PeerRate:
    """One benchmark-eligible site's exact rate inputs."""

    site_code: str
    numerator: int
    denominator: int
    completeness: Fraction

    @property
    def rate(self) -> Fraction:
        return Fraction(self.numerator, self.denominator)


def peer_eligible(submission: AuditDatasetSubmission,
                  fields: tuple[FieldCompleteness, ...]) -> bool:
    """Peers need a complete-enough return and a judgeable denominator."""
    score = completeness_score(fields)
    return (score is not None and score >= COMPLETENESS_THRESHOLD
            and submission.denominator >= submission.definition.minimum_denominator)


@dataclass(frozen=True)
class FunnelLimits:
    """Control limits around the pooled rate at one denominator."""

    pooled_rate: Fraction
    denominator: int
    lower_95: Fraction
    upper_95: Fraction
    lower_998: Fraction
    upper_998: Fraction


# Funnel limits use the normal approximation to the binomial:
# pooled p, standard error sqrt(p(1-p)/n), z = 1.96 for the 95%
# alert band and z = 3.09 for the 99.8% outlier band (the usual
# funnel-plot pair). It is an approximation, documented as such:
# exact binomial tails would need no z at all, and at small n or
# p near 0/1 the bands are indicative, which is why benchmarking
# also requires the case definition's minimum denominator. Limits
# are clamped to [0, 1] and rounded outward to six decimals with
# Decimal arithmetic, so rounding alone never flags a site; a rate
# exactly on a limit is inside it.
_Z_95 = Decimal("1.96")
_Z_998 = Decimal("3.09")
_SIX_PLACES = Decimal("0.000001")


def _limit(centre: Decimal, margin: Decimal, *, upper: bool) -> Fraction:
    raw = centre + margin if upper else centre - margin
    clamped = min(max(raw, Decimal(0)), Decimal(1))
    rounding = ROUND_CEILING if upper else ROUND_FLOOR
    return Fraction(clamped.quantize(_SIX_PLACES, rounding=rounding))


def funnel_limits(pooled_rate: Fraction, denominator: int) -> FunnelLimits:
    """95% and 99.8% funnel bands around ``pooled_rate`` at ``denominator``."""
    if not 0 <= pooled_rate <= 1:
        reject("pooled rate must lie between 0 and 1", "audit_dataset_pooled_out_of_range")
    validation.require_int_range(denominator, "denominator", minimum=1, maximum=MAX_CASES)
    with localcontext() as context:
        context.prec = 28
        centre = Decimal(pooled_rate.numerator) / Decimal(pooled_rate.denominator)
        error = (centre * (1 - centre) / denominator).sqrt()
        return FunnelLimits(pooled_rate, denominator,
                            _limit(centre, _Z_95 * error, upper=False),
                            _limit(centre, _Z_95 * error, upper=True),
                            _limit(centre, _Z_998 * error, upper=False),
                            _limit(centre, _Z_998 * error, upper=True))


def classify_outlier(rate: Fraction, limits: FunnelLimits,
                     *, higher_is_better: bool) -> tuple[OutlierFlag, bool]:
    """Flag a rate against its funnel bands, and whether it is adverse.

    Both tails flag (an implausibly good return is a data question
    too), but only the bad tail for the indicator's direction is
    adverse: below the lower band when higher is better, above the
    upper band when lower is better.
    """
    if rate < limits.lower_998 or rate > limits.upper_998:
        flag = OutlierFlag.OUTLIER
    elif rate < limits.lower_95 or rate > limits.upper_95:
        flag = OutlierFlag.ALERT
    else:
        flag = OutlierFlag.WITHIN
    adverse = rate < limits.lower_95 if higher_is_better else rate > limits.upper_95
    return flag, adverse and flag is not OutlierFlag.WITHIN


def _nearest_rank(sorted_rates: list[Fraction], share: Fraction) -> Fraction:
    """Exact nearest-rank quantile: no interpolation between sites."""
    rank = -(-share.numerator * len(sorted_rates) // share.denominator)
    return sorted_rates[max(rank, 1) - 1]


@dataclass(frozen=True)
class Benchmark:
    """One site against its same-period peers, all fractions exact."""

    submission_id: str
    site_code: str
    indicator: AuditIndicator
    rate: Fraction
    pooled_rate: Fraction
    median_rate: Fraction
    first_quartile: Fraction
    third_quartile: Fraction
    percentile: Fraction
    rank: int
    peers: int
    excluded_peers: int
    completeness: Fraction | None
    funnel: FunnelLimits
    flag: OutlierFlag
    adverse: bool

    @property
    def needs_attention(self) -> bool:
        complete = (self.completeness is not None
                    and self.completeness >= COMPLETENESS_THRESHOLD)
        return self.flag is OutlierFlag.OUTLIER or not complete


def benchmark(submission: AuditDatasetSubmission,
              fields: tuple[FieldCompleteness, ...],
              peers: tuple[PeerRate, ...], *, excluded_peers: int = 0) -> Benchmark:
    """Compare ``submission`` with eligible peers, itself included.

    Percentile is the exact midpoint convention: sites strictly
    below plus half the sites tied, over all peers, so the best of
    four unique rates sits at 7/8 rather than a flattering 1.
    Quartiles are nearest-rank observed rates. Rank is competition
    ranking in the indicator's good direction (1 is best, ties share).
    """
    if submission.rate is None:
        reject("a zero denominator cannot be benchmarked", "audit_dataset_denominator_zero")
    if [peer.site_code for peer in peers].count(submission.site_code) != 1:
        reject("benchmark peers must include the site exactly once",
               "audit_dataset_site_not_in_peers")
    rates = sorted(peer.rate for peer in peers)
    pooled = Fraction(sum(peer.numerator for peer in peers),
                      sum(peer.denominator for peer in peers))
    below = sum(1 for rate in rates if rate < submission.rate)
    tied = sum(1 for rate in rates if rate == submission.rate)
    better = sum(1 for rate in rates
                 if (rate > submission.rate) == submission.definition.higher_is_better
                 and rate != submission.rate)
    limits = funnel_limits(pooled, submission.denominator)
    flag, adverse = classify_outlier(submission.rate, limits,
                                     higher_is_better=submission.definition.higher_is_better)
    return Benchmark(
        submission.submission_id, submission.site_code, submission.indicator,
        submission.rate, pooled, _nearest_rank(rates, Fraction(1, 2)),
        _nearest_rank(rates, Fraction(1, 4)), _nearest_rank(rates, Fraction(3, 4)),
        Fraction(2 * below + tied, 2 * len(rates)), better + 1, len(peers),
        excluded_peers, completeness_score(fields), limits, flag, adverse)
