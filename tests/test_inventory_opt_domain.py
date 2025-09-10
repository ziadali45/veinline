"""Inventory optimisation domain: exact par arithmetic."""

from fractions import Fraction

from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.forecasting import MAX_SERIES_DAYS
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
    rank_candidates,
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



def test_service_level_table_is_monotonic_and_complete() -> None:
    levels = sorted(SERVICE_LEVEL_Z)
    assert levels == [Fraction(4, 5), Fraction(17, 20), Fraction(9, 10),
                      Fraction(19, 20), Fraction(39, 40), Fraction(99, 100),
                      Fraction(199, 200), Fraction(999, 1000)]
    z_values = [SERVICE_LEVEL_Z[level] for level in levels]
    assert z_values == sorted(z_values) and len(set(z_values)) == len(z_values)
    # Higher service never lowers safety stock on the same history.
    safeties = [par_level([0, 6, 0, 6], lead_days=3, review_days=4,
                          service_level=level).protection_safety_stock
                for level in levels]
    assert safeties == sorted(safeties) and safeties[0] < safeties[-1]


def test_par_grows_with_lead_and_review_periods() -> None:
    history = [3, 5, 4, 6, 2]
    short = par_level(history, lead_days=1, review_days=1, service_level=NINETY_FIVE)
    longer_lead = par_level(history, lead_days=4, review_days=1,
                            service_level=NINETY_FIVE)
    longer_review = par_level(history, lead_days=1, review_days=7,
                              service_level=NINETY_FIVE)
    assert short.reorder_point < longer_lead.reorder_point
    assert short.order_up_to < longer_lead.order_up_to < longer_review.order_up_to
    assert longer_review.reorder_point == short.reorder_point
    # Mean 4/day: protection means scale exactly with interval length.
    assert (short.protection_mean, longer_review.protection_mean) == (
        Fraction(8), Fraction(32))


def test_age_shares_sum_to_one_and_freshness_orders_shelves() -> None:
    young = age_profile([AgedUnit(1, 35), AgedUnit(3, 35), AgedUnit(7, 35)])
    old = age_profile([AgedUnit(28, 35), AgedUnit(31, 35), AgedUnit(34, 35)])
    for profile in (young, old):
        shares = [profile.share(bucket) for bucket in AgeBucket]
        assert sum(share for share in shares if share is not None) == Fraction(1)
    assert young.freshness_index is not None and old.freshness_index is not None
    assert young.freshness_index > old.freshness_index
    assert young.mean_remaining_days is not None
    assert old.mean_remaining_days is not None
    assert young.mean_remaining_days - old.mean_remaining_days == Fraction(82, 3)


def test_substitution_cover_platelets_and_universal_recipient() -> None:
    shelf = {BloodGroup.AB_POS: 3, BloodGroup.AB_NEG: 2, BloodGroup.O_NEG: 4,
             BloodGroup.B_POS: 1}
    # AB+ recipient: every group is a compatible red-cell donor.
    cover = substitution_cover(shelf, ComponentType.RED_CELLS, BloodGroup.AB_POS,
                               Fraction(5, 2), par_units=12)
    assert (cover.exact_units, cover.substitute_units) == (3, 7)
    assert cover.incompatible_units == 0 and cover.total_usable_units == 10
    assert cover.total_cover_days == Fraction(4)
    assert cover.shortfall_after_substitution == 2
    # Platelets follow plasma compatibility with the Rh guard.
    platelet = substitution_cover(shelf, ComponentType.PLATELETS,
                                  BloodGroup.O_NEG, Fraction(1))
    assert platelet.exact_units == 4
    assert BloodGroup.AB_POS not in platelet.substitute_groups


def test_simulation_pipeline_prevents_double_ordering() -> None:
    # Position counts pipeline stock, so a large order in transit
    # suppresses reordering even while the shelf itself is empty.
    run = simulate_policy([4, 4, 4, 4, 4], opening_units=4, reorder_point=6,
                          order_up_to=20, lead_days=3, shelf_life_days=35)
    assert [day.ordered_units for day in run.trace] == [20, 0, 0, 0, 0]
    assert run.unmet_units == 8 and run.fulfilled_units == 12
    assert run.trace[3].arrived_units == 20 and run.closing_units == 12


def test_simulation_wastage_only_from_expired_batches() -> None:
    # Short shelf life plus a high par wastes the surplus exactly
    # when its batch ages out, not before.
    run = simulate_policy([1, 1, 1, 1, 1, 1], opening_units=10,
                          reorder_point=0, order_up_to=0, lead_days=1,
                          shelf_life_days=4)
    assert [day.wasted_units for day in run.trace] == [0, 0, 0, 0, 6, 0]
    assert run.fulfilled_units == 4 and run.unmet_units == 2
    assert run.wastage_rate == Fraction(3, 5)


def test_rank_candidates_prefers_fill_then_low_wastage() -> None:
    demand = [3, 3, 3, 3, 3, 3]
    lean = PolicyCandidate(reorder_point=2, order_up_to=6)
    ample = PolicyCandidate(reorder_point=6, order_up_to=12)
    hoarding = PolicyCandidate(reorder_point=12, order_up_to=30)
    ranked = rank_candidates(demand, [lean, hoarding, ample], opening_units=6,
                             lead_days=2, shelf_life_days=5)
    assert ranked[0].fill_rate == Fraction(1)
    assert ranked[-1].candidate == lean and ranked[-1].fill_rate < Fraction(1)
    best = rank_candidates(demand, [lean, ample], opening_units=6, lead_days=2,
                           shelf_life_days=5)[0]
    assert best.candidate == ample and best.run.unmet_units == 0
    # Identical outcomes rank the smaller shelf first.
    twins = rank_candidates([0, 0], [PolicyCandidate(4, 9), PolicyCandidate(2, 5)],
                            opening_units=5, lead_days=1, shelf_life_days=35)
    assert twins[0].candidate.order_up_to == 5
    assert twins[0].fill_rate == Fraction(1)  # zero demand, stated not hidden
    refused("no_candidates", lambda: rank_candidates(
        demand, [], opening_units=0, lead_days=1, shelf_life_days=7))
    refused("duplicate_candidate", lambda: rank_candidates(
        demand, [lean, lean], opening_units=0, lead_days=1, shelf_life_days=7))


def test_demand_history_length_bound() -> None:
    refused("demand_history_too_long",
            lambda: demand_stats([0] * (MAX_SERIES_DAYS + 1)))
    assert demand_stats([1] * MAX_SERIES_DAYS).days == MAX_SERIES_DAYS
