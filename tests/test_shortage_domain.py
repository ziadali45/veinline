"""Shortage domain: exact cover, thresholds, hysteresis."""

from __future__ import annotations

from fractions import Fraction

import pytest

from conftest import refused
from shortage_helpers import changed, make_assessment
from veinline.blood import ComponentType
from veinline.shortage import (
    AlertLevel,
    cover_days,
    effective_level,
    exit_threshold,
    raw_level,
    thresholds_for,
    units_to_reach,
    validate_assessment,
)

RC = ComponentType.RED_CELLS


def test_cover_is_exact_fraction() -> None:
    assert cover_days(40, Fraction(10)) == Fraction(4)
    assert cover_days(7, Fraction(3, 2)) == Fraction(14, 3)
    assert cover_days(0, Fraction(10)) == Fraction(0)
    assert cover_days(40, Fraction(0)) is None  # unbounded, not zero
    refused("available_units_out_of_range", lambda: cover_days(-1, Fraction(1)))
    refused("implausible_daily_use", lambda: cover_days(1, Fraction(-1, 2)))
    refused("daily_use_not_exact", lambda: cover_days(1, 1.5))  # type: ignore[arg-type]


@pytest.mark.parametrize(("component", "cover", "level"), [
    (RC, Fraction(29, 10), AlertLevel.RED),
    (RC, Fraction(3), AlertLevel.AMBER),  # floor itself is the better level
    (RC, Fraction(49, 10), AlertLevel.AMBER),
    (RC, Fraction(5), AlertLevel.GREEN),
    (ComponentType.WHOLE_BLOOD, Fraction(5), AlertLevel.GREEN),
    (ComponentType.PLATELETS, Fraction(19, 10), AlertLevel.RED),
    (ComponentType.PLATELETS, Fraction(2), AlertLevel.AMBER),
    (ComponentType.PLATELETS, Fraction(3), AlertLevel.GREEN),
    (ComponentType.PLASMA, Fraction(69, 10), AlertLevel.RED),
    (ComponentType.PLASMA, Fraction(7), AlertLevel.AMBER),
    (ComponentType.PLASMA, Fraction(14), AlertLevel.GREEN),
    (ComponentType.CRYOPRECIPITATE, Fraction(13), AlertLevel.AMBER),
    (RC, None, AlertLevel.GREEN),
])
def test_threshold_bands_are_exact(component: ComponentType, cover: Fraction | None,
                                   level: AlertLevel) -> None:
    assert raw_level(component, cover) is level


def test_exit_thresholds_add_component_margin() -> None:
    assert exit_threshold(RC, AlertLevel.RED) == Fraction(4)
    assert exit_threshold(RC, AlertLevel.AMBER) == Fraction(6)
    assert exit_threshold(ComponentType.PLATELETS, AlertLevel.AMBER) == Fraction(7, 2)
    assert exit_threshold(ComponentType.PLASMA, AlertLevel.RED) == Fraction(9)
    assert exit_threshold(RC, AlertLevel.GREEN) is None
    assert thresholds_for(RC).exit_margin == Fraction(1)


def test_escalation_is_immediate() -> None:
    assert effective_level(RC, Fraction(2), AlertLevel.GREEN) is AlertLevel.RED
    assert effective_level(RC, Fraction(4), AlertLevel.GREEN) is AlertLevel.AMBER
    assert effective_level(RC, Fraction(2), None) is AlertLevel.RED


def test_deescalation_needs_exit_cover_and_steps_once() -> None:
    # 5.5 days is raw green but inside amber's hysteresis band.
    assert effective_level(RC, Fraction(11, 2), AlertLevel.AMBER) is AlertLevel.AMBER
    assert effective_level(RC, Fraction(6), AlertLevel.AMBER) is AlertLevel.GREEN
    # Red steps to amber only, even at 30 days or unbounded cover.
    assert effective_level(RC, Fraction(30), AlertLevel.RED) is AlertLevel.AMBER
    assert effective_level(RC, None, AlertLevel.RED) is AlertLevel.AMBER
    # 3.5 days is raw amber but has not cleared red's 4-day exit.
    assert effective_level(RC, Fraction(7, 2), AlertLevel.RED) is AlertLevel.RED
    assert effective_level(RC, Fraction(4), AlertLevel.RED) is AlertLevel.AMBER


def test_units_to_reach_ceils_never_rounds() -> None:
    assert units_to_reach(40, Fraction(10), Fraction(5)) == 10
    assert units_to_reach(49, Fraction(10), Fraction(5)) == 1
    assert units_to_reach(50, Fraction(10), Fraction(5)) == 0
    assert units_to_reach(60, Fraction(10), Fraction(5)) == 0
    # Daily use 7/2: green floor needs ceil(35/2) = 18 units.
    assert units_to_reach(10, Fraction(7, 2), Fraction(5)) == 8
    assert units_to_reach(0, Fraction(0), Fraction(5)) == 0


def test_validate_assessment_proves_frozen_levels() -> None:
    record = validate_assessment(make_assessment(site_name=" Central ", notes=" q "))
    assert (record.site_name, record.notes, record.level) == ("Central", "q",
                                                              AlertLevel.AMBER)
    assert record.previous is None
    held = make_assessment(available_units=55, previous=AlertLevel.AMBER)
    assert held.raw_level is AlertLevel.GREEN and held.level is AlertLevel.AMBER
    assert validate_assessment(held).previous is AlertLevel.AMBER
    refused("level_mismatch", lambda: validate_assessment(
        changed(make_assessment(), level=AlertLevel.GREEN)))
    refused("level_mismatch", lambda: validate_assessment(
        changed(make_assessment(), raw_level=AlertLevel.RED)))
    refused("unknown_previous_level", lambda: validate_assessment(
        changed(make_assessment(), previous_level="purple")))
    refused("invalid_assessment_id",
            lambda: validate_assessment(make_assessment("bad id!")))
    refused("blank_site_name",
            lambda: validate_assessment(make_assessment(site_name=" ")))
