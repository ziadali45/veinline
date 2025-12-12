"""Donor iron management: ferritin results, status, and advice.

Ferritin is stored as an exact ``Fraction`` of ng/mL, never a float:
a result sitting on a classification boundary must classify the same
way on every machine, and the trend slope derived from results is
exact for the same reason. Classification thresholds (ng/mL) are
service policy, documented here and nowhere else:

===========  ============  ============  ==============
status       female        male          unspecified
===========  ============  ============  ==============
deficient    < 15          < 15          < 15
borderline   15 to < 30    15 to < 50    15 to < 50
adequate     30 to 150     50 to 300     50 to 150
high         > 150         > 300         > 150
===========  ============  ============  ==============

The deficient line is the widely used 15 ng/mL iron-deficiency
cut-off for both sexes. Borderline runs to the lower end of each
sex's usual reference range, and high starts above its upper end.
An unspecified sex takes the cautious reading of both: the wider
borderline band and the lower high line, so no donor is called
adequate or merely high on an assumption about their sex.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date, timedelta
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.records import Noted, RecordedBy
from veinline.validation import (
    ParseableEnum,
    require_identifier,
    require_int_range,
    require_text,
)

# Outside this band a ferritin reading is a data-entry error (wrong
# unit, misplaced decimal), not a donor result, so it is refused
# rather than classified. The floor is exclusive: zero is no assay.
MAX_PLAUSIBLE_FERRITIN_NG_ML = Fraction(2000)


class IronStatus(ParseableEnum):
    DEFICIENT = "deficient"
    BORDERLINE = "borderline"
    ADEQUATE = "adequate"
    HIGH = "high"

    @property
    def at_risk(self) -> bool:
        """Deficient and borderline donors need action, not routine recall."""
        return self in (IronStatus.DEFICIENT, IronStatus.BORDERLINE)


@dataclass(frozen=True)
class IronThresholds:
    """Boundary lines for one sex; see the module table."""

    deficient_below: Fraction
    adequate_from: Fraction
    high_above: Fraction


_THRESHOLDS: dict[Sex, IronThresholds] = {
    Sex.FEMALE: IronThresholds(Fraction(15), Fraction(30), Fraction(150)),
    Sex.MALE: IronThresholds(Fraction(15), Fraction(50), Fraction(300)),
    Sex.UNSPECIFIED: IronThresholds(Fraction(15), Fraction(50), Fraction(150)),
}


def thresholds_for(sex: Sex) -> IronThresholds:
    return _THRESHOLDS[sex]


def classify_iron(ferritin_ng_ml: Fraction, sex: Sex) -> IronStatus:
    """Classify one exact ferritin value against ``sex`` thresholds."""
    lines = thresholds_for(sex)
    if ferritin_ng_ml < lines.deficient_below:
        return IronStatus.DEFICIENT
    if ferritin_ng_ml < lines.adequate_from:
        return IronStatus.BORDERLINE
    if ferritin_ng_ml > lines.high_above:
        return IronStatus.HIGH
    return IronStatus.ADEQUATE


def parse_ferritin(text: str) -> Fraction:
    """Parse an exact ng/mL value such as ``12.5``; floats never enter."""
    try:
        value = Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"ferritin {text!r} is not a number of ng/mL", "bad_ferritin")
    return require_plausible_ferritin(value)


def require_plausible_ferritin(value: Fraction) -> Fraction:
    if not isinstance(value, Fraction):
        reject("ferritin must be an exact Fraction of ng/mL", "ferritin_not_exact")
    if not Fraction(0) < value <= MAX_PLAUSIBLE_FERRITIN_NG_ML:
        reject(f"ferritin {value} ng/mL is outside the recordable range",
               "implausible_ferritin")
    return value


@dataclass(frozen=True)
class FerritinResult(Noted, RecordedBy):
    """One assayed ferritin result for one donor on one date."""

    result_id: str
    donor_id: str
    ferritin_ng_ml: Fraction
    assayed_on: date
    assay: str

    def status(self, sex: Sex) -> IronStatus:
        return classify_iron(self.ferritin_ng_ml, sex)


def validate_result(result: FerritinResult, *, today: date) -> FerritinResult:
    """Return a normalised result, refusing implausible captures."""
    require_plausible_ferritin(result.ferritin_ng_ml)
    if result.assayed_on > today:
        reject(f"assayed_on {result.assayed_on.isoformat()} is in the future",
               "future_assayed_on")
    return replace(result, result_id=require_identifier(result.result_id, "result_id"),
                   donor_id=require_identifier(result.donor_id, "donor_id"),
                   assay=require_text(result.assay, "assay"),
                   recorded_by=require_text(result.recorded_by, "actor"),
                   notes=result.notes.strip())


class SupplementPreparation(ParseableEnum):
    FERROUS_SULFATE = "ferrous_sulfate"
    FERROUS_FUMARATE = "ferrous_fumarate"
    FERROUS_GLUCONATE = "ferrous_gluconate"
    DIETARY_ONLY = "dietary_only"
    NONE = "none"

    @property
    def is_iron_salt(self) -> bool:
        return self not in (SupplementPreparation.DIETARY_ONLY, SupplementPreparation.NONE)


@dataclass(frozen=True)
class IronSupplementAdvice(Noted):
    """Supplementation advice for one donor; dose is elemental iron
    per dose (not salt weight), alternate-day is doses_per_week < 7."""

    advice_id: str
    donor_id: str
    advised_on: date
    preparation: SupplementPreparation
    elemental_iron_mg: int
    doses_per_week: int
    duration_days: int
    advised_by: str
    based_on_result_id: str | None = None

    @property
    def ends_on(self) -> date | None:
        if not self.duration_days:
            return None
        return self.advised_on + timedelta(days=self.duration_days - 1)


def validate_advice(advice: IronSupplementAdvice, *, today: date) -> IronSupplementAdvice:
    """Return normalised advice, refusing incoherent regimens."""
    if advice.advised_on > today:
        reject(f"advised_on {advice.advised_on.isoformat()} is in the future",
               "future_advised_on")
    if advice.preparation.is_iron_salt:
        require_int_range(advice.elemental_iron_mg, "elemental_iron_mg", minimum=10,
                          maximum=200)
        require_int_range(advice.doses_per_week, "doses_per_week", minimum=1, maximum=14)
        require_int_range(advice.duration_days, "duration_days", minimum=7, maximum=180)
    elif advice.elemental_iron_mg or advice.doses_per_week:
        reject(f"{advice.preparation.value} advice carries no iron dose",
               "dose_without_preparation")
    elif advice.preparation is SupplementPreparation.DIETARY_ONLY:
        require_int_range(advice.duration_days, "duration_days", minimum=7, maximum=365)
    elif advice.duration_days:
        reject("no-supplement advice has no duration", "duration_without_advice")
    based_on = advice.based_on_result_id
    return replace(advice, advice_id=require_identifier(advice.advice_id, "advice_id"),
                   donor_id=require_identifier(advice.donor_id, "donor_id"),
                   advised_by=require_text(advice.advised_by, "actor"),
                   based_on_result_id=(require_identifier(based_on, "based_on_result_id")
                                       if based_on else None),
                   notes=advice.notes.strip())


@dataclass(frozen=True)
class SupplementPlan:
    """The standing recommendation for one iron status."""

    preparation: SupplementPreparation
    elemental_iron_mg: int
    doses_per_week: int
    duration_days: int
    reason_code: str


_PLANS: dict[IronStatus, SupplementPlan] = {
    # 65 mg elemental iron: one standard ferrous sulfate tablet.
    IronStatus.DEFICIENT: SupplementPlan(
        SupplementPreparation.FERROUS_SULFATE, 65, 7, 90, "replace_deficient_stores"),
    IronStatus.BORDERLINE: SupplementPlan(
        SupplementPreparation.FERROUS_SULFATE, 65, 3, 60, "rebuild_borderline_stores"),
    IronStatus.ADEQUATE: SupplementPlan(
        SupplementPreparation.DIETARY_ONLY, 0, 0, 90, "maintain_through_diet"),
    IronStatus.HIGH: SupplementPlan(
        SupplementPreparation.NONE, 0, 0, 0, "investigate_high_ferritin"),
}


def supplement_plan(status: IronStatus) -> SupplementPlan:
    return _PLANS[status]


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
