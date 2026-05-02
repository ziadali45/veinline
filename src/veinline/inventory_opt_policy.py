"""Par-level policy: service levels, demand statistics, safety stock.

Demand is whole issued units per day for one component/group cell.
Every mean, variance, and rate is an exact Fraction; the only
rounding is the ceiling to whole shelf units. Safety stock never
passes through a float square root (see ``ceil_sqrt``). Shelf age,
substitution cover, and policy simulation live in
``veinline.inventory_opt`` and ``veinline.inventory_opt_simulation``
and are re-exported from the former beside this module's names.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, isqrt

from veinline.failures import reject
from veinline.forecasting import MAX_HORIZON_DAYS, MAX_SERIES_DAYS, checked_units
from veinline.validation import require_int_range

MAX_LEAD_DAYS = MAX_REVIEW_DAYS = 90

# One-sided normal service levels and their z values, exact to the
# four decimals inventory practice tabulates. A level outside the
# table is refused, never interpolated: a planner who asks for 96%
# must choose the 95% or 97.5% policy they actually mean.
SERVICE_LEVEL_Z: dict[Fraction, Fraction] = {
    Fraction(80, 100): Fraction(8416, 10000), Fraction(85, 100): Fraction(10364, 10000),
    Fraction(90, 100): Fraction(12816, 10000), Fraction(95, 100): Fraction(16449, 10000),
    Fraction(975, 1000): Fraction(196, 100), Fraction(99, 100): Fraction(23263, 10000),
    Fraction(995, 1000): Fraction(25758, 10000), Fraction(999, 1000): Fraction(30902, 10000),
}


def service_level_z(service_level: Fraction) -> Fraction:
    """Exact tabulated z for ``service_level``; unknown levels refuse."""
    if not isinstance(service_level, Fraction) or service_level not in SERVICE_LEVEL_Z:
        known = ", ".join(str(level) for level in sorted(SERVICE_LEVEL_Z))
        reject(f"service level {service_level} is not tabulated; choose one of {known}",
               "unknown_service_level")
    return SERVICE_LEVEL_Z[service_level]


def checked_demand(demand: Sequence[int]) -> tuple[int, ...]:
    """Validate a daily demand history: non-empty whole units."""
    if not demand:
        reject("demand history must not be empty", "empty_demand_history")
    if len(demand) > MAX_SERIES_DAYS:
        reject(f"demand history exceeds {MAX_SERIES_DAYS} days", "demand_history_too_long")
    return tuple(checked_units(units, "demand_units") for units in demand)


def checked_days(value: int, field: str, *, minimum: int, maximum: int) -> int:
    return require_int_range(value, field, minimum=minimum, maximum=maximum)


@dataclass(frozen=True)
class DemandStats:
    """Exact mean and population variance (divide by n, not n-1:
    the history is the whole window tuned against, so one day has
    variance zero rather than an undefined sample variance)."""

    days: int
    total_units: int
    mean_daily: Fraction
    variance_daily: Fraction
    peak_daily: int


def demand_stats(demand: Sequence[int]) -> DemandStats:
    """Exact statistics of ``demand``; variance by E[x^2] - mean^2."""
    series = checked_demand(demand)
    mean = Fraction(sum(series), len(series))
    mean_square = Fraction(sum(units * units for units in series), len(series))
    return DemandStats(len(series), sum(series), mean, mean_square - mean * mean,
                       max(series))


def ceil_sqrt(value: Fraction) -> int:
    """Smallest whole number whose square is at least ``value``,
    by integer root plus exact correction; no float in the chain."""
    if not isinstance(value, Fraction) or value < 0:
        reject("square root needs a non-negative fraction", "bad_sqrt_value")
    root = isqrt(value.numerator // value.denominator)
    while Fraction(root * root) < value:
        root += 1
    return root


def safety_stock(variance_daily: Fraction, interval_days: int,
                 service_level: Fraction) -> int:
    """Whole safety units over an interval: daily demands treated
    as independent, so interval variance scales with its length and
    safety stock is the exact ceiling of ``z * sqrt(that)``."""
    if not isinstance(variance_daily, Fraction) or variance_daily < 0:
        reject("daily variance must be a non-negative fraction", "bad_variance")
    interval = checked_days(interval_days, "interval_days", minimum=0, maximum=MAX_HORIZON_DAYS)
    return _safety(variance_daily, interval, service_level_z(service_level))


def _safety(variance_daily: Fraction, interval: int, z: Fraction) -> int:
    return ceil_sqrt(z * z * variance_daily * interval)


@dataclass(frozen=True)
class ParLevel:
    """Periodic-review policy for one cell. ``reorder_point`` covers
    lead-time mean plus lead safety; ``order_up_to`` (the par level)
    covers mean and safety over lead + review, because stock ordered
    at a review must last until the next order arrives."""

    stats: DemandStats
    lead_days: int
    review_days: int
    service_level: Fraction
    z: Fraction
    lead_safety_stock: int
    reorder_point: int
    protection_safety_stock: int
    order_up_to: int

    @property
    def par_level(self) -> int:
        return self.order_up_to

    @property
    def lead_mean(self) -> Fraction:
        return self.stats.mean_daily * self.lead_days

    @property
    def lead_variance(self) -> Fraction:
        return self.stats.variance_daily * self.lead_days

    @property
    def protection_mean(self) -> Fraction:
        return self.stats.mean_daily * (self.lead_days + self.review_days)

    @property
    def protection_variance(self) -> Fraction:
        return self.stats.variance_daily * (self.lead_days + self.review_days)


def par_level(demand: Sequence[int], *, lead_days: int, review_days: int,
              service_level: Fraction) -> ParLevel:
    """Derive reorder point and order-up-to par from demand history."""
    stats = demand_stats(demand)
    lead = checked_days(lead_days, "lead_days", minimum=0, maximum=MAX_LEAD_DAYS)
    review = checked_days(review_days, "review_days", minimum=1, maximum=MAX_REVIEW_DAYS)
    z = service_level_z(service_level)
    lead_safety = _safety(stats.variance_daily, lead, z)
    protection = lead + review
    protection_safety = _safety(stats.variance_daily, protection, z)
    return ParLevel(
        stats=stats, lead_days=lead, review_days=review,
        service_level=service_level, z=z, lead_safety_stock=lead_safety,
        reorder_point=ceil(stats.mean_daily * lead) + lead_safety,
        protection_safety_stock=protection_safety,
        order_up_to=ceil(stats.mean_daily * protection) + protection_safety)


@dataclass(frozen=True)
class StockAssessment:
    """Shelf stock judged against a par policy."""

    available: int
    par_level: int
    reorder_point: int

    @property
    def below_par(self) -> bool:
        return self.available < self.par_level

    @property
    def at_or_below_reorder(self) -> bool:
        return self.available <= self.reorder_point

    @property
    def shortfall_units(self) -> int:
        return max(0, self.par_level - self.available)

    @property
    def surplus_units(self) -> int:
        return max(0, self.available - self.par_level)


def assess_stock(available: int, policy: ParLevel) -> StockAssessment:
    """Judge ``available`` against ``policy``; below par is strict."""
    shelf = checked_units(available, "available")
    return StockAssessment(shelf, policy.par_level, policy.reorder_point)

