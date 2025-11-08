"""Demand forecasting and cover arithmetic, exact by construction.

Daily demand is a series of issued units for one component/group
cell. Every rate here is a :class:`~fractions.Fraction`, never a
float, so a forecast of ``5/2`` units a day stays ``5/2`` through
cover and reorder arithmetic; the only rounding is the documented
ceiling when a fractional need becomes whole units to order.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from itertools import pairwise
from math import ceil

from veinline.blood import BloodGroup, ComponentType
from veinline.failures import reject
from veinline.validation import ParseableEnum, require_int_range

MAX_SERIES_DAYS = 3660
MAX_HORIZON_DAYS = 366


class ForecastMethod(ParseableEnum):
    MOVING_AVERAGE = "moving_average"
    EXPONENTIAL = "exponential"


@dataclass(frozen=True)
class DemandPoint:
    day: date
    units: int


@dataclass(frozen=True)
class DemandSeries:
    """Consecutive daily issued units for one stock cell.

    Days must be consecutive with no gaps: a missing day is a data
    hole, not zero demand, so callers zero-fill explicitly (the
    reporting store does) before a series reaches the forecasts.
    """

    component_type: ComponentType
    blood_group: BloodGroup
    points: tuple[DemandPoint, ...]

    def __post_init__(self) -> None:
        checked_points(self.points)

    @property
    def total_units(self) -> int:
        return sum(point.units for point in self.points)

    @property
    def mean_daily(self) -> Fraction:
        return Fraction(self.total_units, len(self.points))

    @property
    def peak(self) -> DemandPoint:
        return max(self.points, key=lambda point: (point.units, point.day))


def checked_points(points: Sequence[DemandPoint]) -> tuple[DemandPoint, ...]:
    """Validate a daily series: non-empty, whole units, consecutive."""
    if not points:
        reject("demand series must not be empty", "empty_demand_series")
    if len(points) > MAX_SERIES_DAYS:
        reject(f"demand series exceeds {MAX_SERIES_DAYS} days", "demand_series_too_long")
    for point in points:
        if isinstance(point.units, bool) or not isinstance(point.units, int) or point.units < 0:
            reject(f"demand on {point.day} must be whole units >= 0", "bad_demand_units")
    for earlier, later in pairwise(points):
        if later.day != earlier.day + timedelta(days=1):
            reject("demand series days must be consecutive", "demand_series_gap")
    return tuple(points)


def zero_filled(start: date, days: int, issued: dict[date, int]) -> tuple[DemandPoint, ...]:
    """Expand sparse per-day issue counts into a consecutive series."""
    span = require_int_range(days, "history_days", minimum=1, maximum=MAX_SERIES_DAYS)
    points = tuple(DemandPoint(start + timedelta(days=offset),
                               issued.get(start + timedelta(days=offset), 0))
                   for offset in range(span))
    return checked_points(points)


def moving_average(points: Sequence[DemandPoint], window: int) -> Fraction:
    """Mean daily demand over the last ``window`` days of the series."""
    series = checked_points(points)
    checked = require_int_range(window, "window", minimum=1, maximum=len(series))
    return Fraction(sum(point.units for point in series[-checked:]), checked)


def exponential_smoothing(points: Sequence[DemandPoint], alpha: Fraction) -> Fraction:
    """Simple exponential smoothing forecast for the next day.

    ``alpha`` in (0, 1] weights the newest day; the level seeds at
    the first day and each later day moves it ``alpha`` of the way
    toward that day's demand. ``alpha = 1`` is yesterday's demand.
    """
    series = checked_points(points)
    if not isinstance(alpha, Fraction) or not Fraction(0) < alpha <= Fraction(1):
        reject("alpha must be a fraction in (0, 1]", "bad_alpha")
    level = Fraction(series[0].units)
    for point in series[1:]:
        level += alpha * (point.units - level)
    return level


def daily_forecast(points: Sequence[DemandPoint], method: ForecastMethod, *,
                   window: int = 7, alpha: Fraction = Fraction(3, 10)) -> Fraction:
    """Next-day demand under ``method``; window caps at series length.

    The window cap is deliberate for short histories: a 3-day series
    with the default 7-day window forecasts its 3-day mean rather
    than refusing, while ``moving_average`` itself stays strict.
    """
    if method is ForecastMethod.EXPONENTIAL:
        return exponential_smoothing(points, alpha)
    return moving_average(points, min(window, len(points)))


def checked_horizon(horizon_days: int) -> int:
    """Validate a forecast horizon in days."""
    return require_int_range(horizon_days, "horizon_days", minimum=1,
                             maximum=MAX_HORIZON_DAYS)


def horizon_demand(daily: Fraction, horizon_days: int) -> int:
    """Whole units needed over the horizon: ceiling of exact demand."""
    checked_daily(daily)
    return ceil(daily * checked_horizon(horizon_days))


def days_of_cover(available: int, daily: Fraction) -> Fraction | None:
    """Exact days the shelf lasts; ``None`` when demand is zero.

    Zero demand means cover is unbounded, not zero days, so callers
    render ``None`` as such instead of a misleading number.
    """
    checked_units(available, "available")
    checked_daily(daily)
    return None if daily == 0 else Fraction(available) / daily


@dataclass(frozen=True)
class ReorderSuggestion:
    available: int
    target: int
    forecast_daily: Fraction
    lead_days: int
    cover_days: int
    desired_units: int
    suggested_units: int

    @property
    def needed(self) -> bool:
        return self.suggested_units > 0


def reorder_suggestion(available: int, target: int, daily: Fraction, *,
                       lead_days: int, cover_days: int) -> ReorderSuggestion:
    """Units to collect/order so stock reaches the higher of target
    and forecast demand over lead time plus desired cover days."""
    checked_units(available, "available")
    checked_units(target, "target")
    checked_daily(daily)
    lead = require_int_range(lead_days, "lead_days", minimum=0, maximum=MAX_HORIZON_DAYS)
    cover = require_int_range(cover_days, "cover_days", minimum=0, maximum=MAX_HORIZON_DAYS)
    if lead + cover == 0:
        reject("lead_days + cover_days must be at least 1", "bad_cover_window")
    desired = max(target, ceil(daily * (lead + cover)))
    return ReorderSuggestion(available, target, daily, lead, cover, desired,
                             max(0, desired - available))


def wastage_rate(*, issued: int, expired: int, discarded: int) -> Fraction | None:
    """Share of resolved units wasted; ``None`` when none resolved.

    The denominator is every unit that left stock in the period
    (issued + expired + discarded), so the rate is always in [0, 1].
    """
    for name, value in (("issued", issued), ("expired", expired), ("discarded", discarded)):
        checked_units(value, name)
    resolved = issued + expired + discarded
    return None if resolved == 0 else Fraction(expired + discarded, resolved)


@dataclass(frozen=True)
class CollectionBalance:
    collected: int
    demand: int
    net: int
    ratio: Fraction | None  # collected per unit of demand; None at zero demand


def collection_balance(collected: int, demand: int) -> CollectionBalance:
    """Collections against demand over the same period, exactly."""
    checked_units(collected, "collected")
    checked_units(demand, "demand")
    ratio = None if demand == 0 else Fraction(collected, demand)
    return CollectionBalance(collected, demand, collected - demand, ratio)


def median_fraction(values: Sequence[int]) -> Fraction | None:
    """Exact median of whole values; ``None`` for an empty sample."""
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return Fraction(ordered[middle])
    return Fraction(ordered[middle - 1] + ordered[middle], 2)


def checked_units(value: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        reject(f"{field} must be whole units >= 0", f"bad_{field}")
    return value


def checked_daily(daily: Fraction) -> Fraction:
    if not isinstance(daily, Fraction) or daily < 0:
        reject("daily demand must be a non-negative fraction", "bad_daily_demand")
    return daily
