"""Shortage domain: exact cover, thresholds, hysteresis."""

from __future__ import annotations

from fractions import Fraction

import pytest

from conftest import refused
from shortage_helpers import changed, make_action, make_assessment
from veinline.blood import BloodGroup, ComponentType
from veinline.shortage import (
    ActionKind,
    AlertLevel,
    cover_after_delivery,
    cover_days,
    effective_level,
    elective_guidance,
    exit_threshold,
    level_after_delivery,
    missing_actions,
    plan_transfer,
    playbook_for,
    prescribed_kinds,
    projected_units,
    raw_level,
    standing,
    substitute_groups,
    thresholds_for,
    units_to_reach,
    validate_action,
    validate_assessment,
)


def test_cover_is_exact_fraction() -> None:
    assert cover_days(40, Fraction(10)) == Fraction(4)
    assert cover_days(7, Fraction(3, 2)) == Fraction(14, 3)
    assert cover_days(0, Fraction(10)) == Fraction(0)
    assert cover_days(40, Fraction(0)) is None  # unbounded, not zero
    refused("available_units_out_of_range", lambda: cover_days(-1, Fraction(1)))
    refused("implausible_daily_use", lambda: cover_days(1, Fraction(-1, 2)))
    refused("daily_use_not_exact", lambda: cover_days(1, 1.5))  # type: ignore[arg-type]


@pytest.mark.parametrize(("component", "cover", "level"), [
    (ComponentType.RED_CELLS, Fraction(29, 10), AlertLevel.RED),
    (ComponentType.RED_CELLS, Fraction(3), AlertLevel.AMBER),  # floor itself is the better level
    (ComponentType.RED_CELLS, Fraction(49, 10), AlertLevel.AMBER),
    (ComponentType.RED_CELLS, Fraction(5), AlertLevel.GREEN),
    (ComponentType.WHOLE_BLOOD, Fraction(5), AlertLevel.GREEN),
    (ComponentType.PLATELETS, Fraction(19, 10), AlertLevel.RED),
    (ComponentType.PLATELETS, Fraction(2), AlertLevel.AMBER),
    (ComponentType.PLATELETS, Fraction(3), AlertLevel.GREEN),
    (ComponentType.PLASMA, Fraction(69, 10), AlertLevel.RED),
    (ComponentType.PLASMA, Fraction(7), AlertLevel.AMBER),
    (ComponentType.PLASMA, Fraction(14), AlertLevel.GREEN),
    (ComponentType.CRYOPRECIPITATE, Fraction(13), AlertLevel.AMBER),
    (ComponentType.RED_CELLS, None, AlertLevel.GREEN),
])
def test_threshold_bands_are_exact(component: ComponentType, cover: Fraction | None,
                                   level: AlertLevel) -> None:
    assert raw_level(component, cover) is level


def test_exit_thresholds_add_component_margin() -> None:
    assert exit_threshold(ComponentType.RED_CELLS, AlertLevel.RED) == Fraction(4)
    assert exit_threshold(ComponentType.RED_CELLS, AlertLevel.AMBER) == Fraction(6)
    assert exit_threshold(ComponentType.PLATELETS, AlertLevel.AMBER) == Fraction(7, 2)
    assert exit_threshold(ComponentType.PLASMA, AlertLevel.RED) == Fraction(9)
    assert exit_threshold(ComponentType.RED_CELLS, AlertLevel.GREEN) is None
    assert thresholds_for(ComponentType.RED_CELLS).exit_margin == Fraction(1)


def test_escalation_is_immediate() -> None:
    assert effective_level(ComponentType.RED_CELLS, Fraction(2), AlertLevel.GREEN) is AlertLevel.RED
    assert effective_level(ComponentType.RED_CELLS, Fraction(4),
                           AlertLevel.GREEN) is AlertLevel.AMBER
    assert effective_level(ComponentType.RED_CELLS, Fraction(2), None) is AlertLevel.RED


def test_deescalation_needs_exit_cover_and_steps_once() -> None:
    # 5.5 days is raw green but inside amber's hysteresis band.
    assert effective_level(ComponentType.RED_CELLS, Fraction(11, 2),
                           AlertLevel.AMBER) is AlertLevel.AMBER
    assert effective_level(ComponentType.RED_CELLS, Fraction(6),
                           AlertLevel.AMBER) is AlertLevel.GREEN
    # Red steps to amber only, even at 30 days or unbounded cover.
    assert effective_level(ComponentType.RED_CELLS, Fraction(30),
                           AlertLevel.RED) is AlertLevel.AMBER
    assert effective_level(ComponentType.RED_CELLS, None, AlertLevel.RED) is AlertLevel.AMBER
    # 3.5 days is raw amber but has not cleared red's 4-day exit.
    assert effective_level(ComponentType.RED_CELLS, Fraction(7, 2),
                           AlertLevel.RED) is AlertLevel.RED
    assert effective_level(ComponentType.RED_CELLS, Fraction(4), AlertLevel.RED) is AlertLevel.AMBER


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


def test_standing_gaps_are_exact_whole_units() -> None:
    amber = standing(make_assessment())  # 40 units, 10/day, 4 days
    assert amber.cover == Fraction(4) and amber.cover_ratio == Fraction(4, 5)
    assert (amber.units_to_amber, amber.units_to_green) == (0, 10)
    assert amber.units_to_exit == 20  # exit amber at 6 days = 60 units
    assert amber.surplus_above_green == 0 and amber.direction == "first"
    assert amber.level.alerting
    red = standing(make_assessment(available_units=25))
    assert red.cover == Fraction(5, 2) and red.level is AlertLevel.RED
    assert (red.units_to_amber, red.units_to_green, red.units_to_exit) == (5, 25, 15)
    green = standing(make_assessment(available_units=75))
    assert green.surplus_above_green == 25 and green.units_to_exit == 0
    assert not green.level.alerting
    unbounded = standing(make_assessment(daily_use=Fraction(0)))
    assert unbounded.cover is None and unbounded.cover_ratio is None
    assert unbounded.level is AlertLevel.GREEN


def test_standing_direction_names_hysteresis() -> None:
    cases = [
        (20, AlertLevel.GREEN, "escalated", AlertLevel.RED),
        (55, AlertLevel.AMBER, "held", AlertLevel.AMBER),
        (60, AlertLevel.AMBER, "de-escalated", AlertLevel.GREEN),
        (40, AlertLevel.AMBER, "unchanged", AlertLevel.AMBER),
        (200, AlertLevel.RED, "de-escalated", AlertLevel.AMBER),
    ]
    for units, previous, direction, level in cases:
        result = standing(make_assessment(available_units=units, previous=previous))
        assert (result.direction, result.level) == (direction, level)


def test_playbook_prescribes_actions_per_level() -> None:
    assert prescribed_kinds(AlertLevel.GREEN) == (
        ActionKind.ROUTINE_STOCKTAKE, ActionKind.STAND_DOWN_NOTICE)
    amber = prescribed_kinds(AlertLevel.AMBER)
    assert ActionKind.TARGETED_GROUP_APPEAL in amber
    assert ActionKind.INTER_SITE_TRANSFER in amber
    assert ActionKind.ELECTIVE_TRIAGE_REVIEW in amber
    assert ActionKind.DONOR_APPEAL not in amber
    red = prescribed_kinds(AlertLevel.RED)
    assert ActionKind.DONOR_APPEAL in red and ActionKind.ELECTIVE_DEFERRAL in red
    assert ActionKind.EMERGENCY_STOCK_REVIEW in red
    steps = {step.kind: step for step in playbook_for(AlertLevel.RED)}
    assert steps[ActionKind.INTER_SITE_TRANSFER].cadence_hours == 6
    assert steps[ActionKind.HOSPITAL_NOTIFICATION].owner == "transfusion manager"
    assert missing_actions(AlertLevel.AMBER, (ActionKind.HOSPITAL_NOTIFICATION,)) == tuple(
        kind for kind in amber if kind is not ActionKind.HOSPITAL_NOTIFICATION)
    assert missing_actions(AlertLevel.GREEN, prescribed_kinds(AlertLevel.GREEN)) == ()
    assert elective_guidance(AlertLevel.GREEN).decision == "proceed"
    assert elective_guidance(AlertLevel.GREEN).review_above_units is None
    assert elective_guidance(AlertLevel.AMBER).review_above_units == 2
    assert elective_guidance(AlertLevel.RED).decision == "defer_non_urgent"


def test_validate_action_cross_field_rules() -> None:
    appeal = validate_action(make_action(notes=" recall "))
    assert appeal.units == 10 and appeal.notes == "recall"
    comm = validate_action(make_action(
        kind=ActionKind.HOSPITAL_NOTIFICATION, units=0,
        hospital_name=" General ", channel="PHONE", acknowledged=True))
    assert (comm.hospital_name, comm.channel, comm.acknowledged) == (
        "General", "phone", True)
    refused("units_required", lambda: validate_action(make_action(units=0)))
    refused("units_not_applicable", lambda: validate_action(make_action(
        kind=ActionKind.ROUTINE_STOCKTAKE, units=3)))
    refused("hospital_required", lambda: validate_action(make_action(
        kind=ActionKind.HOSPITAL_NOTIFICATION, units=0, channel="email")))
    refused("unknown_channel", lambda: validate_action(make_action(
        kind=ActionKind.HOSPITAL_NOTIFICATION, units=0,
        hospital_name="General", channel="fax")))
    refused("communication_fields_not_applicable", lambda: validate_action(
        make_action(hospital_name="General")))
    refused("units_out_of_range", lambda: validate_action(make_action(units=-1)))


def test_substitutes_and_universal_cells() -> None:
    assert substitute_groups(ComponentType.RED_CELLS, BloodGroup.O_NEG) == ()
    assert [g.value for g in substitute_groups(ComponentType.RED_CELLS, BloodGroup.A_POS)] == [
        "O-", "O+", "A-"]
    assert [g.value for g in substitute_groups(
        ComponentType.PLASMA, BloodGroup.O_NEG)] == [
        "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"]  # O recipient: all plasma fits
    assert standing(make_assessment()).universal_donor  # O- red cells
    assert not standing(make_assessment(
        component_type=ComponentType.PLASMA)).universal_donor
    assert standing(make_assessment(
        component_type=ComponentType.PLASMA,
        blood_group=BloodGroup.AB_POS)).universal_donor


def test_projection_and_delivery_levels_are_exact() -> None:
    record = make_assessment(available_units=25)  # red, 5/2 days
    assert projected_units(record, Fraction(1)) == Fraction(15)
    assert projected_units(record, Fraction(7, 2)) == Fraction(-10)
    assert standing(record).units_after_one_day == Fraction(15)
    refused("implausible_projection_days",
            lambda: projected_units(record, Fraction(-1)))
    assert cover_after_delivery(record, 25) == Fraction(5)
    # Raw green after delivery, but red steps down only to amber.
    assert level_after_delivery(record, 175) is AlertLevel.AMBER
    assert level_after_delivery(record, 0) is AlertLevel.RED
    refused("added_units_out_of_range",
            lambda: cover_after_delivery(record, -1))


def test_transfer_plan_allocates_donor_surplus_only() -> None:
    recipient = standing(make_assessment(available_units=20))  # red, needs 30
    north = standing(make_assessment(
        "SH-N", site_name="North", available_units=75))  # surplus 25
    east = standing(make_assessment(
        "SH-E", site_name="East", available_units=60,
        blood_group=BloodGroup.A_POS))  # A+ cannot supply O- red cells
    west = standing(make_assessment(
        "SH-W", site_name="West", available_units=55))  # surplus 5
    same_site = standing(make_assessment("SH-S", available_units=500))
    plan = plan_transfer(recipient, (west, east, same_site, north))
    assert [(offer.site_name, offer.units) for offer in plan.offers] == [
        ("North", 25), ("West", 5)]
    assert plan.needed_units == 30 and plan.offered_units == 30
    assert plan.closes_gap and plan.remaining_gap == 0
    # Delivery to raw green still steps red down only to amber.
    assert plan.resulting_level is AlertLevel.AMBER
    short = plan_transfer(recipient, (west,))
    assert short.remaining_gap == 25 and not short.closes_gap
    assert short.resulting_level is AlertLevel.RED
    green = plan_transfer(standing(make_assessment(available_units=80)), (north,))
    assert green.needed_units == 0 and green.offers == () and green.closes_gap
    refused("transfer_component_mismatch", lambda: plan_transfer(recipient, (
        standing(make_assessment(
            "SH-P", site_name="North",
            component_type=ComponentType.PLATELETS)),)))
