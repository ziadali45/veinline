"""Inventory optimisation domain: exact par arithmetic."""

from fractions import Fraction

from conftest import refused
from veinline.inventory_opt import (
    assess_stock,
    ceil_sqrt,
    demand_stats,
    par_level,
    safety_stock,
    service_level_z,
)

NINETY_FIVE = Fraction(95, 100)


def test_demand_stats_exact_mean_variance_peak() -> None:
    stats = demand_stats([2, 4, 4, 6])
    assert (stats.days, stats.total_units, stats.peak_daily) == (4, 16, 6)
    assert (stats.mean_daily, stats.variance_daily) == (Fraction(4), Fraction(2))
    pair = demand_stats([1, 2])
    assert (pair.mean_daily, pair.variance_daily) == (Fraction(3, 2), Fraction(1, 4))
    assert demand_stats([5]).variance_daily == Fraction(0)


def test_service_level_z_table_exact_and_closed() -> None:
    assert service_level_z(NINETY_FIVE) == Fraction(16449, 10000)
    assert service_level_z(Fraction(975, 1000)) == Fraction(49, 25)
    assert service_level_z(Fraction(999, 1000)) == Fraction(30902, 10000)
    refused("unknown_service_level", lambda: service_level_z(Fraction(96, 100)))
    refused("unknown_service_level", lambda: service_level_z(Fraction(1)))


def test_ceil_sqrt_exact_without_floats() -> None:
    assert [ceil_sqrt(Fraction(v)) for v in (0, 1, 4, 5)] == [0, 1, 2, 3]
    assert ceil_sqrt(Fraction(1, 4)) == 1
    assert ceil_sqrt(Fraction(17, 4)) == 3
    refused("bad_sqrt_value", lambda: ceil_sqrt(Fraction(-1)))


def test_par_level_reorder_and_order_up_to() -> None:
    policy = par_level([2, 4, 4, 6], lead_days=2, review_days=3, service_level=NINETY_FIVE)
    assert (policy.lead_mean, policy.lead_variance) == (Fraction(8), Fraction(4))
    assert (policy.lead_safety_stock, policy.reorder_point) == (4, 12)
    assert (policy.protection_mean, policy.protection_variance) == (Fraction(20), Fraction(10))
    assert policy.protection_safety_stock == 6  # ceil(1.6449 * sqrt(10))
    assert policy.order_up_to == policy.par_level == 26


def test_par_level_zero_variance_and_zero_demand() -> None:
    steady = par_level([3, 3, 3], lead_days=2, review_days=2,
                       service_level=Fraction(99, 100))
    assert (steady.reorder_point, steady.order_up_to) == (6, 12)
    assert steady.lead_safety_stock == 0
    idle = par_level([0, 0], lead_days=0, review_days=7, service_level=NINETY_FIVE)
    assert (idle.reorder_point, idle.order_up_to) == (0, 0)
    assert safety_stock(Fraction(2), 0, NINETY_FIVE) == 0


def test_assess_stock_below_par_shortfall_surplus() -> None:
    policy = par_level([2, 4, 4, 6], lead_days=2, review_days=3, service_level=NINETY_FIVE)
    below = assess_stock(20, policy)
    assert below.below_par and not below.at_or_below_reorder
    assert (below.shortfall_units, below.surplus_units) == (6, 0)
    at_par = assess_stock(26, policy)
    assert not at_par.below_par and at_par.shortfall_units == 0
    assert assess_stock(30, policy).surplus_units == 4
    assert assess_stock(12, policy).at_or_below_reorder


