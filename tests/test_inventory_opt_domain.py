"""Inventory optimisation domain: exact par arithmetic."""

from fractions import Fraction

from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.inventory_opt import (
    SERVICE_LEVEL_Z,
    AgeBucket,
    AgedUnit,
    ParLevel,
    PolicyCandidate,
    age_bucket,
    age_profile,
    assess_stock,
    ceil_sqrt,
    demand_stats,
    par_level,
    safety_stock,
    service_level_z,
    simulate_policy,
    substitution_cover,
)

NINETY_FIVE = Fraction(95, 100)


def example_policy() -> ParLevel:
    return par_level([2, 4, 4, 6], lead_days=2, review_days=3,
                     service_level=NINETY_FIVE)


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
    policy = example_policy()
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
    policy = example_policy()
    below = assess_stock(20, policy)
    assert below.below_par and not below.at_or_below_reorder
    assert (below.shortfall_units, below.surplus_units) == (6, 0)
    at_par = assess_stock(26, policy)
    assert not at_par.below_par and at_par.shortfall_units == 0
    assert assess_stock(30, policy).surplus_units == 4
    assert assess_stock(12, policy).at_or_below_reorder



def test_par_inputs_refused_not_clamped() -> None:
    refused("empty_demand_history", lambda: demand_stats([]))
    refused("bad_demand_units", lambda: demand_stats([1, -1]))
    refused("bad_demand_units", lambda: demand_stats([True]))
    refused("lead_days_out_of_range", lambda: par_level(
        [1], lead_days=91, review_days=1, service_level=NINETY_FIVE))
    refused("review_days_out_of_range", lambda: par_level(
        [1], lead_days=1, review_days=0, service_level=NINETY_FIVE))
    refused("bad_variance", lambda: safety_stock(Fraction(-1), 2, NINETY_FIVE))


def test_age_buckets_exact_boundaries() -> None:
    shelf = 40
    cases = [(0, AgeBucket.FRESH), (9, AgeBucket.FRESH), (10, AgeBucket.MID),
             (19, AgeBucket.MID), (20, AgeBucket.AGEING), (29, AgeBucket.AGEING),
             (30, AgeBucket.OLD), (39, AgeBucket.OLD), (40, AgeBucket.EXPIRED),
             (55, AgeBucket.EXPIRED)]
    for age, bucket in cases:
        assert age_bucket(AgedUnit(age, shelf)) is bucket, age


def test_age_profile_counts_shares_freshness() -> None:
    profile = age_profile([AgedUnit(0, 40), AgedUnit(10, 40), AgedUnit(20, 40),
                           AgedUnit(30, 40), AgedUnit(44, 40)])
    assert profile.total_units == 5
    assert [profile.count(bucket) for bucket in AgeBucket] == [1, 1, 1, 1, 1]
    assert profile.share(AgeBucket.OLD) == Fraction(1, 5)
    assert profile.mean_age_days == Fraction(104, 5)
    assert profile.mean_remaining_days == Fraction(96, 5)
    # freshness: 1 + 3/4 + 1/2 + 1/4 + 0 (expired floored), over 5
    assert profile.freshness_index == Fraction(1, 2)
    assert profile.oldest_age_days == 44


def test_age_profile_empty_and_refusals() -> None:
    empty = age_profile([])
    assert empty.total_units == 0 and empty.freshness_index is None
    assert empty.share(AgeBucket.FRESH) is None and empty.oldest_age_days is None
    refused("bad_age_days", lambda: age_profile([AgedUnit(-1, 40)]))
    refused("shelf_life_days_out_of_range", lambda: age_profile([AgedUnit(1, 0)]))


def test_substitution_cover_red_cells_exact() -> None:
    shelf = {BloodGroup.A_POS: 6, BloodGroup.A_NEG: 2, BloodGroup.O_POS: 3,
             BloodGroup.O_NEG: 1, BloodGroup.B_POS: 5, BloodGroup.AB_POS: 4}
    cover = substitution_cover(shelf, ComponentType.RED_CELLS, BloodGroup.A_POS,
                               Fraction(2), par_units=15)
    assert (cover.exact_units, cover.substitute_units) == (6, 6)
    assert cover.incompatible_units == 9 and cover.total_usable_units == 12
    assert set(cover.substitute_groups) == {BloodGroup.A_NEG, BloodGroup.O_POS,
                                            BloodGroup.O_NEG}
    assert cover.exact_cover_days == Fraction(3)
    assert cover.total_cover_days == Fraction(6)
    assert cover.cover_gain_days == Fraction(3)
    assert cover.substitution_share == Fraction(1, 2)
    assert cover.shortfall_after_substitution == 3


def test_substitution_cover_plasma_reverses_and_zero_demand() -> None:
    # Plasma: AB is the universal donor, O recipient takes any group.
    shelf = {BloodGroup.O_NEG: 2, BloodGroup.AB_POS: 2, BloodGroup.A_POS: 2}
    cover = substitution_cover(shelf, ComponentType.PLASMA, BloodGroup.O_NEG,
                               Fraction(0))
    assert cover.exact_units == 2 and cover.substitute_units == 4
    assert cover.incompatible_units == 0
    assert cover.exact_cover_days is None and cover.cover_gain_days is None
    assert cover.shortfall_after_substitution is None
    empty = substitution_cover({}, ComponentType.RED_CELLS, BloodGroup.O_NEG,
                               Fraction(1), par_units=4)
    assert empty.substitution_share is None and empty.total_cover_days == Fraction(0)
    assert empty.shortfall_after_substitution == 4
    refused("bad_available", lambda: substitution_cover(
        {BloodGroup.O_NEG: -1}, ComponentType.RED_CELLS, BloodGroup.O_NEG, Fraction(1)))


def test_simulation_reorder_cycle_exact() -> None:
    run = simulate_policy([3, 3, 3, 3], opening_units=10, reorder_point=4,
                          order_up_to=10, lead_days=2, shelf_life_days=35)
    assert [day.closing_units for day in run.trace] == [7, 4, 1, 4]
    assert [day.ordered_units for day in run.trace] == [0, 6, 0, 6]
    assert run.trace[3].arrived_units == 6
    assert (run.total_demand, run.fulfilled_units, run.unmet_units) == (12, 12, 0)
    assert (run.orders_placed, run.units_ordered, run.closing_units) == (2, 12, 4)
    assert run.fill_rate == Fraction(1) and run.wastage_rate == Fraction(0)
    assert run.average_closing_units == Fraction(4) and not run.had_stockout


def test_simulation_stockout_fill_rate_exact() -> None:
    run = simulate_policy([5, 5], opening_units=3, reorder_point=10,
                          order_up_to=10, lead_days=1, shelf_life_days=35)
    assert (run.fulfilled_units, run.unmet_units, run.stockout_days) == (8, 2, 1)
    assert run.fill_rate == Fraction(4, 5) and run.stockout_rate == Fraction(1, 2)
    assert run.had_stockout and run.closing_units == 5


def test_simulation_expiry_wastage_and_opening_age() -> None:
    run = simulate_policy([1, 0, 0, 0], opening_units=5, reorder_point=0,
                          order_up_to=0, lead_days=1, shelf_life_days=3)
    assert [day.closing_units for day in run.trace] == [4, 4, 4, 0]
    assert run.wastage_units == 4 and run.wastage_rate == Fraction(4, 5)
    assert run.average_closing_units == Fraction(3)
    aged = simulate_policy([0, 0], opening_units=5, reorder_point=0, order_up_to=0,
                           lead_days=1, shelf_life_days=3, opening_age_days=2)
    assert aged.wastage_units == 5 and aged.fill_rate is None


def test_simulation_review_period_and_fefo() -> None:
    run = simulate_policy([2, 2, 2, 2], opening_units=4, reorder_point=3,
                          order_up_to=8, lead_days=1, shelf_life_days=35,
                          review_days=2)
    assert [day.ordered_units for day in run.trace] == [0, 8, 0, 0]
    assert run.closing_units == 4 and run.orders_placed == 1
    fefo = simulate_policy([0, 3, 0], opening_units=5, reorder_point=10,
                           order_up_to=10, lead_days=1, shelf_life_days=4,
                           opening_age_days=2)
    # Demand takes the ageing opening batch first, so only its
    # remaining 2 expire; LIFO would waste all 5.
    assert fefo.wastage_units == 2 and fefo.closing_units == 8


def test_simulation_refusals() -> None:
    base = {"opening_units": 1, "reorder_point": 1, "order_up_to": 2,
            "lead_days": 1, "shelf_life_days": 7}
    refused("par_below_reorder", lambda: simulate_policy(
        [1], **{**base, "order_up_to": 0}))
    refused("lead_days_out_of_range", lambda: simulate_policy(
        [1], **{**base, "lead_days": 0}))
    refused("shelf_life_days_out_of_range", lambda: simulate_policy(
        [1], **{**base, "shelf_life_days": 0}))
    refused("bad_opening_units", lambda: simulate_policy(
        [1], **{**base, "opening_units": -1}))
    refused("empty_demand_history", lambda: simulate_policy([], **base))

