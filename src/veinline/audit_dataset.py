"""National transfusion audit dataset: site submissions, benchmarked.

Sites submit one aggregate return per indicator and period: eligible
cases, exclusions, and the numerator/denominator the case definition
names, plus per-field completeness counts over the eligible cases.
Completeness is a weighted exact fraction (identity and indication
weigh more than a timestamp), validation separates impossible counts
(refused) from incomplete returns (stored, flagged, exit 1), and
benchmarking compares a site with same-period peers by exact rates,
percentiles and quartiles, with funnel-plot control limits from the
documented normal approximation to the binomial. Nothing is clamped
or silently dropped: excluded peers are counted, not hidden.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from fractions import Fraction

from veinline import validation
from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import require_aware

MAX_CASES = 1_000_000
MAX_PERIOD_DAYS = 366
LATE_SUBMISSION_DAYS = 90
COMPLETENESS_THRESHOLD = Fraction(19, 20)
MAX_EXCLUDED_SHARE = Fraction(1, 5)


class AuditIndicator(validation.ParseableEnum):
    APPROPRIATE_RED_CELL = "appropriate_red_cell"
    SINGLE_UNIT_RED_CELL = "single_unit_red_cell"
    CONSENT_DOCUMENTED = "consent_documented"
    TRACEABILITY_COMPLETE = "traceability_complete"
    PREOP_ANAEMIA_SCREENED = "preop_anaemia_screened"
    APPROPRIATE_PLATELET = "appropriate_platelet"
    COMPONENT_WASTAGE = "component_wastage"


@dataclass(frozen=True)
class CaseDefinition:
    """What one indicator counts, and which direction is better."""

    indicator: AuditIndicator
    title: str
    numerator_definition: str
    denominator_definition: str
    higher_is_better: bool
    minimum_denominator: int


def _definition(indicator: AuditIndicator, title: str, numerator: str,
                denominator: str, *, higher: bool, minimum: int) -> CaseDefinition:
    return CaseDefinition(indicator, title, numerator, denominator, higher, minimum)


CASE_DEFINITIONS: dict[AuditIndicator, CaseDefinition] = {
    item.indicator: item for item in (
        _definition(AuditIndicator.APPROPRIATE_RED_CELL, "Appropriate red-cell transfusion",
                    "red-cell episodes meeting the guideline indication and threshold",
                    "all red-cell transfusion episodes in the period", higher=True, minimum=30),
        _definition(AuditIndicator.SINGLE_UNIT_RED_CELL, "Single-unit red-cell policy",
                    "red-cell episodes of one unit followed by reassessment",
                    "all red-cell transfusion episodes in the period", higher=True, minimum=30),
        _definition(AuditIndicator.CONSENT_DOCUMENTED, "Consent documented",
                    "transfused patients with consent or best-interests record",
                    "all transfused patients in the period", higher=True, minimum=30),
        _definition(AuditIndicator.TRACEABILITY_COMPLETE, "Traceability complete",
                    "issued units with a recorded final fate",
                    "all units issued in the period", higher=True, minimum=50),
        _definition(AuditIndicator.PREOP_ANAEMIA_SCREENED, "Pre-operative anaemia screened",
                    "elective patients screened for anaemia before surgery",
                    "elective patients in procedures with expected blood loss",
                    higher=True, minimum=30),
        _definition(AuditIndicator.APPROPRIATE_PLATELET, "Appropriate platelet transfusion",
                    "platelet episodes meeting the guideline indication and count",
                    "all platelet transfusion episodes in the period", higher=True, minimum=20),
        _definition(AuditIndicator.COMPONENT_WASTAGE, "Component wastage",
                    "units wasted after issue or expiry at the site",
                    "all units issued to the site in the period", higher=False, minimum=50),
    )}


@dataclass(frozen=True)
class DatasetField:
    """One required dataset field and its completeness weight."""

    field_name: str
    weight: int


# Identity, indication and outcome carry the audit; a missing
# timestamp weakens a case without voiding it, hence the weights.
REQUIRED_FIELDS: tuple[DatasetField, ...] = (
    DatasetField("case_ref", 3), DatasetField("indication", 3),
    DatasetField("component_type", 2), DatasetField("units_transfused", 2),
    DatasetField("pre_transfusion_hb", 2), DatasetField("consent_recorded", 2),
    DatasetField("outcome_recorded", 2), DatasetField("transfused_at", 1),
)
FIELD_WEIGHTS = {item.field_name: item.weight for item in REQUIRED_FIELDS}


@dataclass(frozen=True)
class AuditDatasetSubmission(Noted):
    """One site's aggregate return for one indicator and period."""

    submission_id: str
    site_code: str
    period_start: date
    period_end: date
    indicator: AuditIndicator
    eligible_cases: int
    excluded_cases: int
    denominator: int
    numerator: int
    submitted_at: datetime
    actor: str

    @property
    def definition(self) -> CaseDefinition:
        return CASE_DEFINITIONS[self.indicator]

    @property
    def rate(self) -> Fraction | None:
        return None if not self.denominator else Fraction(self.numerator, self.denominator)


@dataclass(frozen=True)
class FieldCompleteness:
    """How many eligible cases carried one required field."""

    submission_id: str
    field_name: str
    present_count: int
    expected_count: int

    @property
    def fraction(self) -> Fraction | None:
        if not self.expected_count:
            return None
        return Fraction(self.present_count, self.expected_count)


def completeness_score(fields: tuple[FieldCompleteness, ...]) -> Fraction | None:
    """Weighted present over weighted expected, exact; None if no cases."""
    weighted_present = sum(FIELD_WEIGHTS[item.field_name] * item.present_count
                           for item in fields)
    weighted_expected = sum(FIELD_WEIGHTS[item.field_name] * item.expected_count
                            for item in fields)
    return None if not weighted_expected else Fraction(weighted_present, weighted_expected)


def validate_submission(
        submission: AuditDatasetSubmission,
        fields: tuple[FieldCompleteness, ...],
) -> tuple[AuditDatasetSubmission, tuple[FieldCompleteness, ...]]:
    """Normalise a return, refusing impossible cross-field counts.

    Incomplete-but-possible returns pass here and are flagged by
    ``validation_report``; counts that cannot all be true at once
    (numerator above denominator, exclusions not reconciling with
    eligibility, a field expected on other than every eligible case)
    are unusable input and refused outright.
    """
    require_aware(submission.submitted_at, message="submitted_at must carry a timezone")
    if submission.period_end < submission.period_start:
        reject("period_end must not be before period_start", "audit_dataset_period_inverted")
    if (submission.period_end - submission.period_start).days + 1 > MAX_PERIOD_DAYS:
        reject(f"an audit period spans at most {MAX_PERIOD_DAYS} days",
               "audit_dataset_period_too_long")
    if submission.submitted_at.date() < submission.period_end:
        reject("a return cannot be submitted before its period ends",
               "audit_dataset_submitted_early")
    for name in ("eligible_cases", "excluded_cases", "denominator", "numerator"):
        validation.require_int_range(getattr(submission, name), name,
                                     minimum=0, maximum=MAX_CASES)
    if submission.numerator > submission.denominator:
        reject("numerator must not exceed denominator", "audit_dataset_numerator_above_denominator")
    if submission.denominator + submission.excluded_cases != submission.eligible_cases:
        reject("denominator plus excluded_cases must equal eligible_cases",
               "audit_dataset_cases_unreconciled")
    checked = validation.cleaned_record(
        submission, submission_id=validation.require_identifier,
        site_code=validation.require_identifier,
        actor=(validation.require_text, "actor"))
    names = [item.field_name.strip() for item in fields]
    if sorted(names) != sorted(FIELD_WEIGHTS):
        reject("completeness must report each required field exactly once: "
               + ", ".join(FIELD_WEIGHTS), "audit_dataset_fields_incomplete")
    checked_fields = []
    for item in fields:
        validation.require_int_range(item.present_count, "present_count",
                                     minimum=0, maximum=MAX_CASES)
        if item.expected_count != checked.eligible_cases:
            reject(f"field {item.field_name.strip()} is expected on every eligible case "
                   f"({checked.eligible_cases}), not {item.expected_count}",
                   "audit_dataset_expected_mismatch")
        if item.present_count > item.expected_count:
            reject(f"field {item.field_name.strip()} present above its expected count",
                   "audit_dataset_present_above_expected")
        checked_fields.append(FieldCompleteness(
            checked.submission_id, item.field_name.strip(),
            item.present_count, item.expected_count))
    order = {name: index for index, name in enumerate(FIELD_WEIGHTS)}
    checked_fields.sort(key=lambda item: order[item.field_name])
    return checked, tuple(checked_fields)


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
