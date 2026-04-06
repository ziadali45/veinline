"""Capacity domain: exact throughput, gap, ratios, scenarios."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest

from capacity_helpers import make_inputs, make_plan, make_scenario
from conftest import refused
from veinline.capacity import (
    assess,
    assess_scenario,
    extended_minutes_needed,
    extra_sessions_needed,
    scenario_inputs,
    validate_inputs,
    validate_plan,
    validate_scenario,
)


def test_station_throughput_and_gap_are_exact() -> None:
    result = assess(make_inputs())
    assert (result.chair_cycle_minutes, result.bed_cycle_minutes) == (45, 90)
    assert (result.chair_slots_per_session, result.bed_slots_per_session) == (8, 4)
    assert (result.chair_capacity, result.bed_capacity) == (1600, 320)
    assert result.station_capacity == 1920
    assert (result.nurse_capacity, result.screener_capacity) == (3840, 2160)
    assert result.medical_officer_capacity == 2880
    assert result.effective_capacity == 1920
    assert result.per_session_capacity == 96
    assert result.bottleneck == "stations"
    assert result.demand_gap == 80 and result.shortfall
    assert result.coverage == Fraction(24, 25)
    assert result.shortfall_fraction == Fraction(1, 25)
    assert result.expected_usable == Fraction(1728)
    assert result.chair_share == Fraction(5, 6)
    assert (result.idle_chair_minutes, result.idle_bed_minutes) == (0, 0)


def test_staff_ratios_and_required_staff_are_exact() -> None:
    result = assess(make_inputs())
    assert result.stations_per_nurse == Fraction(7, 4)
    assert result.nurses_per_station == Fraction(4, 7)
    assert result.screeners_per_station == Fraction(3, 14)
    assert result.medical_officers_per_station == Fraction(1, 7)
    assert result.chairs_per_nurse == Fraction(5, 4)
    assert result.beds_per_nurse == Fraction(1, 2)
    assert (result.required_nurses, result.required_screeners) == (4, 3)
    assert result.required_medical_officers == 2
    assert (result.nurse_shortfall, result.screener_shortfall,
            result.medical_officer_shortfall) == (0, 0, 0)


def test_nurse_ceiling_binds_and_names_shortfall() -> None:
    result = assess(make_inputs(nurses=2))
    assert result.effective_capacity == 960
    assert result.bottleneck == "nurses"
    assert result.demand_gap == 1040
    assert result.coverage == Fraction(12, 25)
    assert result.shortfall_fraction == Fraction(13, 25)
    assert result.expected_usable == Fraction(864)
    assert result.nurse_shortfall == 2
    assert result.stations_per_nurse == Fraction(7)


def test_tie_names_staff_before_stations() -> None:
    # Four nurses exactly match station capacity; adding chairs
    # cannot help, so the bottleneck must name nurses.
    result = assess(make_inputs(nurses=4))
    assert result.nurse_capacity == result.station_capacity == 1920
    assert result.bottleneck == "nurses"


def test_session_tail_minutes_are_idle_not_carried() -> None:
    result = assess(make_inputs(session_minutes=350))
    assert (result.chair_slots_per_session, result.bed_slots_per_session) == (7, 3)
    assert (result.chair_capacity, result.bed_capacity) == (1400, 240)
    assert result.effective_capacity == 1640
    assert result.idle_chair_minutes == 10 * 20 * 35
    assert result.idle_bed_minutes == 4 * 20 * 80
    assert result.coverage == Fraction(41, 50)


def test_surplus_and_zero_demand() -> None:
    surplus = assess(make_inputs(demand_donations=1800))
    assert surplus.demand_gap == -120 and not surplus.shortfall
    assert surplus.coverage == Fraction(16, 15)
    assert surplus.shortfall_fraction == Fraction(0)
    assert extra_sessions_needed(surplus) == 0
    assert extended_minutes_needed(surplus.inputs) == 0
    zero = assess(make_inputs(demand_donations=0))
    assert zero.coverage is None and zero.shortfall_fraction is None
    assert zero.demand_gap == -1920


def test_extra_session_scenario_closes_gap_exactly() -> None:
    result = assess_scenario(make_plan(), make_scenario(extra_sessions=1))
    assert result.variant.effective_capacity == 2016
    assert result.capacity_gain == 96
    assert result.usable_gain == Fraction(432, 5)
    assert result.variant.demand_gap == -16
    assert result.closes_gap
    assert result.extra_sessions_needed == 1
    # 45 extra minutes lift chairs to 9 slots: 1800 + 320 >= 2000.
    assert result.extended_minutes_needed == 45


def test_extended_hours_scenario_yield() -> None:
    result = assess_scenario(make_plan(), make_scenario(extended_minutes=60))
    assert result.variant.inputs.session_minutes == 420
    assert result.variant.effective_capacity == 2120
    assert result.capacity_gain == 200
    assert result.usable_gain == Fraction(180)
    assert result.closes_gap


def test_extra_chairs_run_into_screener_ceiling() -> None:
    result = assess_scenario(make_plan(), make_scenario(extra_chairs=2))
    assert result.variant.station_capacity == 2240
    assert result.variant.effective_capacity == 2160
    assert result.variant.bottleneck == "screeners"
    assert result.capacity_gain == 240


def test_staff_only_scenario_gains_nothing_when_stations_bind() -> None:
    result = assess_scenario(make_plan(), make_scenario(extra_nurses=1))
    assert result.capacity_gain == 0
    assert result.usable_gain == Fraction(0)
    assert not result.closes_gap
    assert result.variant.demand_gap == 80


def test_extended_minutes_unreachable_under_staff_ceiling() -> None:
    inputs = make_inputs(nurses=1, demand_donations=100_000)
    assert extended_minutes_needed(inputs) is None


def test_scenario_inputs_apply_every_delta() -> None:
    scenario = make_scenario(extra_sessions=2, extended_minutes=30, extra_chairs=1,
                             extra_beds=1, extra_nurses=1, extra_screeners=1,
                             extra_medical_officers=1)
    inputs = scenario_inputs(make_plan(), scenario)
    assert (inputs.sessions, inputs.session_minutes) == (22, 390)
    assert (inputs.chairs, inputs.beds) == (11, 5)
    assert (inputs.nurses, inputs.screeners, inputs.medical_officers) == (9, 4, 3)
    assert inputs.demand_donations == 2000


@pytest.mark.parametrize(("changes", "code"), [
    ({"chairs": 0, "beds": 0}, "no_stations"),
    ({"sessions": 0}, "sessions_out_of_range"),
    ({"session_minutes": 961}, "session_minutes_out_of_range"),
    ({"nurses": 0}, "nurses_out_of_range"),
    ({"demand_donations": -1}, "demand_donations_out_of_range"),
    ({"yield_fraction": Fraction(0)}, "implausible_yield_fraction"),
    ({"yield_fraction": Fraction(11, 10)}, "implausible_yield_fraction"),
    ({"turnaround_minutes": -5}, "turnaround_minutes_out_of_range"),
])
def test_invalid_inputs_refused(changes: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_inputs(make_inputs(**changes)))


def test_plan_and_scenario_validation() -> None:
    plan = validate_plan(replace(make_plan(), centre_name="  Central  ", notes=" q "))
    assert plan.centre_name == "Central" and plan.notes == "q"
    refused("invalid_plan_id", lambda: validate_plan(make_plan("bad id!")))
    refused("blank_centre_name",
            lambda: validate_plan(replace(make_plan(), centre_name=" ")))
    refused("empty_scenario", lambda: validate_scenario(make_scenario()))
    refused("extra_sessions_out_of_range",
            lambda: validate_scenario(make_scenario(extra_sessions=-1)))
    refused("extended_minutes_out_of_range",
            lambda: validate_scenario(make_scenario(extended_minutes=481)))


def test_scenario_variant_must_stay_runnable() -> None:
    plan = make_plan(session_minutes=960)
    refused("session_minutes_out_of_range",
            lambda: scenario_inputs(plan, make_scenario(extended_minutes=1)))


def test_beds_only_centre() -> None:
    result = assess(make_inputs(chairs=0, beds=10))
    assert result.chair_capacity == 0
    assert result.bed_capacity == 800
    assert result.chair_share == Fraction(0)
    assert result.chairs_per_nurse == Fraction(0)
    assert result.beds_per_nurse == Fraction(5, 4)
