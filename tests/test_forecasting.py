"""Exact forecast arithmetic: fractions in, fractions out."""

from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction

import pytest

from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.forecasting import (
    DemandPoint,
    DemandSeries,
    ForecastMethod,
    collection_balance,
    daily_forecast,
    days_of_cover,
    exponential_smoothing,
    horizon_demand,
    median_fraction,
    moving_average,
    reorder_suggestion,
    wastage_rate,
    zero_filled,
)

START = date(2026, 12, 1)


def series(*units: int) -> tuple[DemandPoint, ...]:
    return tuple(DemandPoint(START + timedelta(days=i), value) for i, value in enumerate(units))


def test_series_validation_and_summary() -> None:
    demand = DemandSeries(ComponentType.RED_CELLS, BloodGroup.O_NEG, series(2, 0, 5, 5))
    assert demand.total_units == 12
    assert demand.mean_daily == Fraction(3)
    assert demand.peak == DemandPoint(date(2026, 12, 4), 5)
    refused("empty_demand_series", lambda: DemandSeries(
        ComponentType.PLASMA, BloodGroup.A_POS, ()))
    gap = (DemandPoint(START, 1), DemandPoint(START + timedelta(days=2), 1))
    refused("demand_series_gap", lambda: moving_average(gap, 1))
    refused("bad_demand_units", lambda: moving_average(series(1, -1), 1))
    refused("bad_demand_units", lambda: moving_average(
        (DemandPoint(START, True),), 1))  # type: ignore[arg-type]


def test_zero_filled_expands_sparse_counts() -> None:
    points = zero_filled(START, 4, {START: 3, START + timedelta(days=3): 1})
    assert [point.units for point in points] == [3, 0, 0, 1]
    refused("history_days_out_of_range", lambda: zero_filled(START, 0, {}))


def test_moving_average_exact_and_window_checked() -> None:
    assert moving_average(series(1, 2, 3, 4), 3) == Fraction(3)
    assert moving_average(series(1, 2, 4), 3) == Fraction(7, 3)
    assert moving_average(series(9, 1), 1) == Fraction(1)
    refused("window_out_of_range", lambda: moving_average(series(1, 2), 3))
    refused("window_out_of_range", lambda: moving_average(series(1, 2), 0))


def test_exponential_smoothing_exact_levels() -> None:
    # alpha 1/2: 4 -> 4+1/2*(8-4)=6 -> 6+1/2*(2-6)=4.
    assert exponential_smoothing(series(4, 8, 2), Fraction(1, 2)) == Fraction(4)
    # alpha 3/10: 10 -> 10+3/10*(0-10)=7 -> 7+3/10*(10-7)=79/10.
    assert exponential_smoothing(series(10, 0, 10), Fraction(3, 10)) == Fraction(79, 10)
    assert exponential_smoothing(series(3, 7), Fraction(1)) == Fraction(7)
    assert exponential_smoothing(series(6), Fraction(3, 10)) == Fraction(6)
    for alpha in (Fraction(0), Fraction(3, 2), Fraction(-1, 2)):
        refused("bad_alpha", lambda a=alpha: exponential_smoothing(series(1), a))


def test_daily_forecast_dispatch_and_short_history_cap() -> None:
    assert daily_forecast(series(2, 4), ForecastMethod.MOVING_AVERAGE, window=7) == Fraction(3)
    assert daily_forecast(series(4, 8), ForecastMethod.EXPONENTIAL,
                          alpha=Fraction(1, 2)) == Fraction(6)
    assert ForecastMethod.parse("exponential") is ForecastMethod.EXPONENTIAL
    refused("unknown_forecast_method", lambda: ForecastMethod.parse("arima"))


def test_cover_horizon_and_reorder_exact() -> None:
    assert days_of_cover(10, Fraction(5, 2)) == Fraction(4)
    assert days_of_cover(0, Fraction(1, 3)) == Fraction(0)
    assert days_of_cover(10, Fraction(0)) is None
    refused("bad_available", lambda: days_of_cover(-1, Fraction(1)))
    refused("bad_daily_demand", lambda: days_of_cover(1, Fraction(-1, 2)))
    assert horizon_demand(Fraction(5, 2), 7) == 18  # ceil(35/2)
    assert horizon_demand(Fraction(0), 7) == 0
    refused("horizon_days_out_of_range", lambda: horizon_demand(Fraction(1), 0))
    # Desired = max(target 12, ceil(5/2 * (2+5))=18); shelf 10 -> order 8.
    suggestion = reorder_suggestion(10, 12, Fraction(5, 2), lead_days=2, cover_days=5)
    assert (suggestion.desired_units, suggestion.suggested_units) == (18, 8)
    assert suggestion.needed
    # Target dominates a quiet forecast; a full shelf needs nothing.
    quiet = reorder_suggestion(20, 12, Fraction(1, 10), lead_days=2, cover_days=5)
    assert (quiet.desired_units, quiet.suggested_units, quiet.needed) == (12, 0, False)
    refused("bad_cover_window", lambda: reorder_suggestion(
        0, 0, Fraction(1), lead_days=0, cover_days=0))
    refused("bad_target", lambda: reorder_suggestion(
        0, -1, Fraction(1), lead_days=1, cover_days=0))


def test_wastage_balance_and_median() -> None:
    assert wastage_rate(issued=80, expired=15, discarded=5) == Fraction(1, 5)
    assert wastage_rate(issued=0, expired=3, discarded=1) == Fraction(1)
    assert wastage_rate(issued=0, expired=0, discarded=0) is None
    refused("bad_expired", lambda: wastage_rate(issued=1, expired=-1, discarded=0))
    balance = collection_balance(45, 60)
    assert (balance.net, balance.ratio) == (-15, Fraction(3, 4))
    assert collection_balance(5, 0).ratio is None
    refused("bad_collected", lambda: collection_balance(-1, 0))
    assert median_fraction([30, 10, 20]) == Fraction(20)
    assert median_fraction([10, 21]) == Fraction(31, 2)
    assert median_fraction([]) is None


@pytest.mark.parametrize("units", [(0,), (0, 0, 0)])
def test_zero_demand_forecasts_stay_zero(units: tuple[int, ...]) -> None:
    assert moving_average(series(*units), len(units)) == Fraction(0)
    assert exponential_smoothing(series(*units), Fraction(3, 10)) == Fraction(0)


def test_demand_series_length_cap_is_exact() -> None:
    at_cap = DemandSeries(ComponentType.PLATELETS, BloodGroup.B_POS, series(*([1] * 3660)))
    assert at_cap.total_units == 3660 and at_cap.mean_daily == Fraction(1)
    refused("demand_series_too_long", lambda: DemandSeries(
        ComponentType.PLATELETS, BloodGroup.B_POS, series(*([1] * 3661))))
