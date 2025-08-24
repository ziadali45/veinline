"""Inventory optimisation: par levels, age profile, policy simulation.

Demand is whole issued units per day for one component/group cell.
Every mean, variance, and rate is an exact Fraction; the only
rounding is the ceiling to whole shelf units. Safety stock never
passes through a float square root (see ``ceil_sqrt``). Beside
forecasting (what demand will be), this answers how much to hold,
when to reorder, how fresh the shelf is, and what a policy would
have done against the demand that actually happened.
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
    while root > 0 and Fraction((root - 1) * (root - 1)) >= value:
        root -= 1
    return root


def safety_stock(variance_daily: Fraction, interval_days: int,
                 service_level: Fraction) -> int:
    """Whole safety units over an interval: daily demands treated
    as independent, so interval variance scales with its length and
    safety stock is the exact ceiling of ``z * sqrt(that)``."""
    if not isinstance(variance_daily, Fraction) or variance_daily < 0:
        reject("daily variance must be a non-negative fraction", "bad_variance")
    interval = require_int_range(interval_days, "interval_days", minimum=0,
                                 maximum=MAX_HORIZON_DAYS)
    z = service_level_z(service_level)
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
    lead_mean: Fraction
    lead_variance: Fraction
    lead_safety_stock: int
    reorder_point: int
    protection_mean: Fraction
    protection_variance: Fraction
    protection_safety_stock: int
    order_up_to: int

    @property
    def par_level(self) -> int:
        return self.order_up_to


def par_level(demand: Sequence[int], *, lead_days: int, review_days: int,
              service_level: Fraction) -> ParLevel:
    """Derive reorder point and order-up-to par from demand history."""
    stats = demand_stats(demand)
    lead = require_int_range(lead_days, "lead_days", minimum=0, maximum=MAX_LEAD_DAYS)
    review = require_int_range(review_days, "review_days", minimum=1,
                               maximum=MAX_REVIEW_DAYS)
    z = service_level_z(service_level)
    lead_safety = safety_stock(stats.variance_daily, lead, service_level)
    protection = lead + review
    protection_safety = safety_stock(stats.variance_daily, protection, service_level)
    return ParLevel(
        stats=stats, lead_days=lead, review_days=review,
        service_level=service_level, z=z,
        lead_mean=stats.mean_daily * lead,
        lead_variance=stats.variance_daily * lead,
        lead_safety_stock=lead_safety,
        reorder_point=ceil(stats.mean_daily * lead) + lead_safety,
        protection_mean=stats.mean_daily * protection,
        protection_variance=stats.variance_daily * protection,
        protection_safety_stock=protection_safety,
        order_up_to=ceil(stats.mean_daily * protection) + protection_safety)


@dataclass(frozen=True)
class StockAssessment:
    """Shelf stock judged against a par policy."""

    available: int
    par_level: int
    reorder_point: int
    below_par: bool
    at_or_below_reorder: bool
    shortfall_units: int  # units to reach par; zero at or above par
    surplus_units: int  # units above par; zero at or below par


def assess_stock(available: int, policy: ParLevel) -> StockAssessment:
    """Judge ``available`` against ``policy``; below par is strict."""
    shelf = checked_units(available, "available")
    return StockAssessment(
        available=shelf, par_level=policy.par_level,
        reorder_point=policy.reorder_point,
        below_par=shelf < policy.par_level,
        at_or_below_reorder=shelf <= policy.reorder_point,
        shortfall_units=max(0, policy.par_level - shelf),
        surplus_units=max(0, shelf - policy.par_level))
