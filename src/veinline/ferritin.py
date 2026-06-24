"""Ferritin interval, deferral, and trend recommendations.

Classification and advice records live in
veinline.ferritin_records and are re-exported here."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.ferritin_records import (
    MAX_PLAUSIBLE_FERRITIN_NG_ML,
    FerritinResult,
    IronStatus,
    IronSupplementAdvice,
    IronThresholds,
    SupplementPlan,
    SupplementPreparation,
    classify_iron,
    parse_ferritin,
    require_plausible_ferritin,
    supplement_plan,
    thresholds_for,
    validate_advice,
    validate_result,
)
from veinline.validation import (
    ParseableEnum,
    require_int_range,
)

__all__ = [
    "DEPLETION_RISK_HORIZON_DAYS",
    "FREQUENT_DONATIONS_PER_YEAR",
    "MAX_PLAUSIBLE_FERRITIN_NG_ML",
    "MAX_RECOMMENDED_INTERVAL_DAYS",
    "VERY_FREQUENT_DONATIONS_PER_YEAR",
    "DeferralRecommendation",
    "FerritinResult",
    "FerritinTrend",
    "IntervalRecommendation",
    "IronStatus",
    "IronSupplementAdvice",
    "IronThresholds",
    "SupplementPlan",
    "SupplementPreparation",
    "TrendDirection",
    "classify_iron",
    "deferral_recommendation",
    "parse_ferritin",
    "recommend_interval",
    "require_plausible_ferritin",
    "risk_reasons",
    "supplement_plan",
    "thresholds_for",
    "trend_analysis",
    "validate_advice",
    "validate_result",
]

@dataclass(frozen=True)
class IntervalRecommendation:
    """Donation interval adjusted for iron status and frequency."""

    status: IronStatus
    base_interval_days: int
    recommended_interval_days: int
    donations_last_year: int
    reason_codes: tuple[str, ...]
    earliest_next_on: date | None = None

    @property
    def extra_days(self) -> int:
        return self.recommended_interval_days - self.base_interval_days


_STATUS_EXTRA_DAYS = {IronStatus.DEFICIENT: 84, IronStatus.BORDERLINE: 42,
                      IronStatus.ADEQUATE: 0, IronStatus.HIGH: 0}
MAX_RECOMMENDED_INTERVAL_DAYS = 224
FREQUENT_DONATIONS_PER_YEAR = 3
VERY_FREQUENT_DONATIONS_PER_YEAR = 4


def recommend_interval(ferritin_ng_ml: Fraction, sex: Sex, *, donations_last_year: int,
                       base_interval_days: int = 84,
                       last_donation_on: date | None = None) -> IntervalRecommendation:
    """Adjust the base interval for ferritin and donation frequency.

    Deficiency doubles the standard interval, borderline adds half,
    frequent donors add more, and adequate-but-low ferritin in a
    frequent donor counts as heading for borderline. Past the cap
    the answer is deferral and recheck, not a longer interval.
    """
    require_int_range(donations_last_year, "donations_last_year", minimum=0, maximum=52)
    require_int_range(base_interval_days, "base_interval_days", minimum=1, maximum=365)
    status = classify_iron(ferritin_ng_ml, sex)
    extra = _STATUS_EXTRA_DAYS[status]
    reasons = [f"ferritin_{status.value}"] if extra else []
    if donations_last_year >= VERY_FREQUENT_DONATIONS_PER_YEAR:
        extra += 28
        reasons.append("very_frequent_donor")
    elif donations_last_year == FREQUENT_DONATIONS_PER_YEAR:
        extra += 14
        reasons.append("frequent_donor")
    low_adequate = ferritin_ng_ml < thresholds_for(sex).adequate_from + 20
    frequent = donations_last_year >= FREQUENT_DONATIONS_PER_YEAR
    if status is IronStatus.ADEQUATE and frequent and low_adequate:
        extra += 28
        reasons.append("low_adequate_ferritin")
    recommended = base_interval_days + extra
    if recommended > MAX_RECOMMENDED_INTERVAL_DAYS:
        recommended = MAX_RECOMMENDED_INTERVAL_DAYS
        reasons.append("interval_capped")
    earliest = (last_donation_on + timedelta(days=recommended)
                if last_donation_on is not None else None)
    return IntervalRecommendation(status, base_interval_days, recommended,
                                  donations_last_year, tuple(reasons), earliest)


@dataclass(frozen=True)
class DeferralRecommendation:
    """Whether iron status alone should defer the donor, and recheck."""

    recommended: bool
    deferred_until: date | None
    recheck_on: date
    reason_code: str


def deferral_recommendation(result: FerritinResult, sex: Sex) -> DeferralRecommendation:
    """Deficiency defers 90 days; other statuses only set recheck.
    Borderline keeps donating on the extended interval; high needs
    investigation (a referral), not a donation deferral."""
    status = result.status(sex)
    if status is IronStatus.DEFICIENT:
        until = result.assayed_on + timedelta(days=90)
        return DeferralRecommendation(True, until, until, "ferritin_deficient")
    recheck_days = {IronStatus.BORDERLINE: 84, IronStatus.ADEQUATE: 365,
                    IronStatus.HIGH: 90}[status]
    return DeferralRecommendation(False, None,
                                  result.assayed_on + timedelta(days=recheck_days),
                                  f"ferritin_{status.value}")


class TrendDirection(ParseableEnum):
    FALLING = "falling"
    STABLE = "stable"
    RISING = "rising"
    INSUFFICIENT_DATA = "insufficient_data"


# A slope within 1 ng/mL per 30 days is assay noise, not a trend.
_STABLE_SLOPE_PER_DAY = Fraction(1, 30)
DEPLETION_RISK_HORIZON_DAYS = 180


@dataclass(frozen=True)
class FerritinTrend:
    """Least-squares trend over one donor's results, exact throughout."""

    donor_id: str
    result_count: int
    first_on: date
    last_on: date
    latest_ng_ml: Fraction
    latest_status: IronStatus
    slope_per_day: Fraction | None
    direction: TrendDirection
    days_to_deficient: Fraction | None
    projected_depletion_on: date | None

    @property
    def slope_per_30_days(self) -> Fraction | None:
        return None if self.slope_per_day is None else self.slope_per_day * 30

    def projected_value_on(self, day: date) -> Fraction | None:
        """Trend-line ferritin on ``day``, floored at zero."""
        if self.slope_per_day is None:
            return None
        projected = self.latest_ng_ml + self.slope_per_day * (day - self.last_on).days
        return max(Fraction(0), projected)


def _least_squares_slope(points: list[tuple[int, Fraction]]) -> Fraction | None:
    count = len(points)
    sum_x = sum(x for x, _ in points)
    sum_y = sum((y for _, y in points), Fraction(0))
    sum_xy = sum((x * y for x, y in points), Fraction(0))
    sum_xx = sum(x * x for x, _ in points)
    denominator = count * sum_xx - sum_x * sum_x
    if denominator == 0:  # every result on one date: no slope exists
        return None
    return (count * sum_xy - sum_x * sum_y) / denominator


def trend_analysis(results: list[FerritinResult] | tuple[FerritinResult, ...],
                   sex: Sex) -> FerritinTrend:
    """Trend one donor's results and project when stores deplete.

    Depletion is crossing the deficient line at the fitted slope;
    a donor already deficient depletes on their latest assay date,
    and a flat or rising trend never depletes on this projection.
    """
    if not results:
        reject("trend needs at least one ferritin result", "no_ferritin_results")
    ordered = sorted(results, key=lambda r: (r.assayed_on, r.result_id))
    if len({r.donor_id for r in ordered}) > 1:
        reject("trend results span more than one donor", "mixed_donor_results")
    first, latest = ordered[0], ordered[-1]
    points = [((r.assayed_on - first.assayed_on).days, r.ferritin_ng_ml) for r in ordered]
    slope = _least_squares_slope(points) if len(points) > 1 else None
    if slope is None:
        direction = TrendDirection.INSUFFICIENT_DATA
    elif slope < -_STABLE_SLOPE_PER_DAY:
        direction = TrendDirection.FALLING
    elif slope > _STABLE_SLOPE_PER_DAY:
        direction = TrendDirection.RISING
    else:
        direction = TrendDirection.STABLE
    deficient_below = thresholds_for(sex).deficient_below
    days_to_deficient: Fraction | None = None
    depletion_on: date | None = None
    if latest.ferritin_ng_ml < deficient_below:
        days_to_deficient, depletion_on = Fraction(0), latest.assayed_on
    elif slope is not None and slope < 0:
        days_to_deficient = (latest.ferritin_ng_ml - deficient_below) / -slope
        depletion_on = latest.assayed_on + timedelta(days=math.ceil(days_to_deficient))
    return FerritinTrend(latest.donor_id, len(ordered), first.assayed_on, latest.assayed_on,
                         latest.ferritin_ng_ml, latest.status(sex), slope, direction,
                         days_to_deficient, depletion_on)


def risk_reasons(latest: FerritinResult, sex: Sex, trend: FerritinTrend | None,
                 donations_last_year: int) -> tuple[str, ...]:
    """Why a donor is at risk of iron depletion; empty means not at risk.

    Deficient and borderline donors are at risk outright. An adequate
    donor joins them when the trend projects depletion inside the
    horizon, or when frequent donation meets a low-adequate value.
    High ferritin is an investigation, not a depletion risk.
    """
    status = latest.status(sex)
    reasons = [f"ferritin_{status.value}"] if status.at_risk else []
    if (trend is not None and trend.projected_depletion_on is not None
            and status is not IronStatus.DEFICIENT
            and (trend.projected_depletion_on - trend.last_on).days
            <= DEPLETION_RISK_HORIZON_DAYS):
        reasons.append("projected_depletion_within_180_days")
    low_adequate = latest.ferritin_ng_ml < thresholds_for(sex).adequate_from + 20
    if (status is IronStatus.ADEQUATE and low_adequate
            and donations_last_year >= FREQUENT_DONATIONS_PER_YEAR):
        reasons.append("frequent_donor_low_adequate")
    return tuple(reasons)
