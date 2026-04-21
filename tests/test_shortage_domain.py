"""Shortage domain: exact cover, thresholds, hysteresis."""

from __future__ import annotations

from fractions import Fraction

import pytest

from conftest import refused
from shortage_helpers import changed, make_action, make_assessment
from veinline import shortage as sh
from veinline.blood import BloodGroup, ComponentType


def test_cover_is_exact_fraction() -> None:
    assert sh.cover_days(40, Fraction(10)) == Fraction(4)
    assert sh.cover_days(7, Fraction(3, 2)) == Fraction(14, 3)
    assert sh.cover_days(0, Fraction(10)) == Fraction(0)
    assert sh.cover_days(40, Fraction(0)) is None  # unbounded, not zero
    refused("available_units_out_of_range", lambda: sh.cover_days(-1, Fraction(1)))
    refused("implausible_daily_use", lambda: sh.cover_days(1, Fraction(-1, 2)))
    refused("daily_use_not_exact", lambda: sh.cover_days(1, 1.5))  # type: ignore[arg-type]


@pytest.mark.parametrize(("component", "cover", "level"), [
    (ComponentType.RED_CELLS, Fraction(29, 10), sh.AlertLevel.RED),
    (ComponentType.RED_CELLS, Fraction(3), sh.AlertLevel.AMBER),  # floor itself is the better level
    (ComponentType.RED_CELLS, Fraction(49, 10), sh.AlertLevel.AMBER),
    (ComponentType.RED_CELLS, Fraction(5), sh.AlertLevel.GREEN),
    (ComponentType.WHOLE_BLOOD, Fraction(5), sh.AlertLevel.GREEN),
    (ComponentType.PLATELETS, Fraction(19, 10), sh.AlertLevel.RED),
    (ComponentType.PLATELETS, Fraction(2), sh.AlertLevel.AMBER),
    (ComponentType.PLATELETS, Fraction(3), sh.AlertLevel.GREEN),
    (ComponentType.PLASMA, Fraction(69, 10), sh.AlertLevel.RED),
    (ComponentType.PLASMA, Fraction(7), sh.AlertLevel.AMBER),
    (ComponentType.PLASMA, Fraction(14), sh.AlertLevel.GREEN),
    (ComponentType.CRYOPRECIPITATE, Fraction(13), sh.AlertLevel.AMBER),
    (ComponentType.RED_CELLS, None, sh.AlertLevel.GREEN),
])
def test_threshold_bands_are_exact(component: ComponentType, cover: Fraction | None,
                                   level: sh.AlertLevel) -> None:
    assert sh.raw_level(component, cover) is level


def test_exit_thresholds_add_component_margin() -> None:
    assert sh.exit_threshold(ComponentType.RED_CELLS, sh.AlertLevel.RED) == Fraction(4)
    assert sh.exit_threshold(ComponentType.RED_CELLS, sh.AlertLevel.AMBER) == Fraction(6)
    assert sh.exit_threshold(ComponentType.PLATELETS, sh.AlertLevel.AMBER) == Fraction(7, 2)
    assert sh.exit_threshold(ComponentType.PLASMA, sh.AlertLevel.RED) == Fraction(9)
    assert sh.exit_threshold(ComponentType.RED_CELLS, sh.AlertLevel.GREEN) is None
    assert sh.thresholds_for(ComponentType.RED_CELLS).exit_margin == Fraction(1)


def test_escalation_is_immediate() -> None:
    assert sh.effective_level(ComponentType.RED_CELLS, Fraction(2),
                              sh.AlertLevel.GREEN) is sh.AlertLevel.RED
    assert sh.effective_level(ComponentType.RED_CELLS, Fraction(4),
                           sh.AlertLevel.GREEN) is sh.AlertLevel.AMBER
    assert sh.effective_level(ComponentType.RED_CELLS, Fraction(2), None) is sh.AlertLevel.RED


def test_deescalation_needs_exit_cover_and_steps_once() -> None:
    # 5.5 days is raw green but inside amber's hysteresis band.
    assert sh.effective_level(ComponentType.RED_CELLS, Fraction(11, 2),
                           sh.AlertLevel.AMBER) is sh.AlertLevel.AMBER
    assert sh.effective_level(ComponentType.RED_CELLS, Fraction(6),
                           sh.AlertLevel.AMBER) is sh.AlertLevel.GREEN
    # Red steps to amber only, even at 30 days or unbounded cover.
    assert sh.effective_level(ComponentType.RED_CELLS, Fraction(30),
                           sh.AlertLevel.RED) is sh.AlertLevel.AMBER
    assert sh.effective_level(ComponentType.RED_CELLS, None,
                              sh.AlertLevel.RED) is sh.AlertLevel.AMBER
    # 3.5 days is raw amber but has not cleared red's 4-day exit.
    assert sh.effective_level(ComponentType.RED_CELLS, Fraction(7, 2),
                           sh.AlertLevel.RED) is sh.AlertLevel.RED
    assert sh.effective_level(ComponentType.RED_CELLS, Fraction(4),
                              sh.AlertLevel.RED) is sh.AlertLevel.AMBER


def test_units_to_reach_ceils_never_rounds() -> None:
    assert sh.units_to_reach(40, Fraction(10), Fraction(5)) == 10
    assert sh.units_to_reach(49, Fraction(10), Fraction(5)) == 1
    assert sh.units_to_reach(50, Fraction(10), Fraction(5)) == 0
    assert sh.units_to_reach(60, Fraction(10), Fraction(5)) == 0
    # Daily use 7/2: green floor needs ceil(35/2) = 18 units.
    assert sh.units_to_reach(10, Fraction(7, 2), Fraction(5)) == 8
    assert sh.units_to_reach(0, Fraction(0), Fraction(5)) == 0


def test_validate_assessment_proves_frozen_levels() -> None:
    record = sh.validate_assessment(make_assessment(site_name=" Central ", notes=" q "))
    assert (record.site_name, record.notes, record.level) == ("Central", "q",
                                                              sh.AlertLevel.AMBER)
    assert record.previous is None
    held = make_assessment(available_units=55, previous=sh.AlertLevel.AMBER)
    assert held.raw_level is sh.AlertLevel.GREEN and held.level is sh.AlertLevel.AMBER
    assert sh.validate_assessment(held).previous is sh.AlertLevel.AMBER
    refused("level_mismatch", lambda: sh.validate_assessment(
        changed(make_assessment(), level=sh.AlertLevel.GREEN)))
    refused("level_mismatch", lambda: sh.validate_assessment(
        changed(make_assessment(), raw_level=sh.AlertLevel.RED)))
    refused("unknown_previous_level", lambda: sh.validate_assessment(
        changed(make_assessment(), previous_level="purple")))
    refused("invalid_assessment_id",
            lambda: sh.validate_assessment(make_assessment("bad id!")))
    refused("blank_site_name",
            lambda: sh.validate_assessment(make_assessment(site_name=" ")))


def test_standing_gaps_are_exact_whole_units() -> None:
    amber = sh.standing(make_assessment())  # 40 units, 10/day, 4 days
    assert amber.cover == Fraction(4) and amber.cover_ratio == Fraction(4, 5)
    assert (amber.units_to_amber, amber.units_to_green) == (0, 10)
    assert amber.units_to_exit == 20  # exit amber at 6 days = 60 units
    assert amber.surplus_above_green == 0 and amber.direction == "first"
    assert amber.level.alerting
    red = sh.standing(make_assessment(available_units=25))
    assert red.cover == Fraction(5, 2) and red.level is sh.AlertLevel.RED
    assert (red.units_to_amber, red.units_to_green, red.units_to_exit) == (5, 25, 15)
    green = sh.standing(make_assessment(available_units=75))
    assert green.surplus_above_green == 25 and green.units_to_exit == 0
    assert not green.level.alerting
    unbounded = sh.standing(make_assessment(daily_use=Fraction(0)))
    assert unbounded.cover is None and unbounded.cover_ratio is None
    assert unbounded.level is sh.AlertLevel.GREEN


def test_standing_direction_names_hysteresis() -> None:
    cases = [
        (20, sh.AlertLevel.GREEN, "escalated", sh.AlertLevel.RED),
        (55, sh.AlertLevel.AMBER, "held", sh.AlertLevel.AMBER),
        (60, sh.AlertLevel.AMBER, "de-escalated", sh.AlertLevel.GREEN),
        (40, sh.AlertLevel.AMBER, "unchanged", sh.AlertLevel.AMBER),
        (200, sh.AlertLevel.RED, "de-escalated", sh.AlertLevel.AMBER),
    ]
    for units, previous, direction, level in cases:
        result = sh.standing(make_assessment(available_units=units, previous=previous))
        assert (result.direction, result.level) == (direction, level)


def test_playbook_prescribes_actions_per_level() -> None:
    assert sh.prescribed_kinds(sh.AlertLevel.GREEN) == (
        sh.ActionKind.ROUTINE_STOCKTAKE, sh.ActionKind.STAND_DOWN_NOTICE)
    amber = sh.prescribed_kinds(sh.AlertLevel.AMBER)
    assert sh.ActionKind.TARGETED_GROUP_APPEAL in amber
    assert sh.ActionKind.INTER_SITE_TRANSFER in amber
    assert sh.ActionKind.ELECTIVE_TRIAGE_REVIEW in amber
    assert sh.ActionKind.DONOR_APPEAL not in amber
    red = sh.prescribed_kinds(sh.AlertLevel.RED)
    assert sh.ActionKind.DONOR_APPEAL in red and sh.ActionKind.ELECTIVE_DEFERRAL in red
    assert sh.ActionKind.EMERGENCY_STOCK_REVIEW in red
    steps = {step.kind: step for step in sh.playbook_for(sh.AlertLevel.RED)}
    assert steps[sh.ActionKind.INTER_SITE_TRANSFER].cadence_hours == 6
    assert steps[sh.ActionKind.HOSPITAL_NOTIFICATION].owner == "transfusion manager"
    assert sh.missing_actions(sh.AlertLevel.AMBER, (sh.ActionKind.HOSPITAL_NOTIFICATION,)) == tuple(
        kind for kind in amber if kind is not sh.ActionKind.HOSPITAL_NOTIFICATION)
    assert sh.missing_actions(sh.AlertLevel.GREEN, sh.prescribed_kinds(sh.AlertLevel.GREEN)) == ()
    assert sh.elective_guidance(sh.AlertLevel.GREEN).decision == "proceed"
    assert sh.elective_guidance(sh.AlertLevel.GREEN).review_above_units is None
    assert sh.elective_guidance(sh.AlertLevel.AMBER).review_above_units == 2
    assert sh.elective_guidance(sh.AlertLevel.RED).decision == "defer_non_urgent"


def test_validate_action_cross_field_rules() -> None:
    appeal = sh.validate_action(make_action(notes=" recall "))
    assert appeal.units == 10 and appeal.notes == "recall"
    comm = sh.validate_action(make_action(
        kind=sh.ActionKind.HOSPITAL_NOTIFICATION, units=0,
        hospital_name=" General ", channel="PHONE", acknowledged=True))
    assert (comm.hospital_name, comm.channel, comm.acknowledged) == (
        "General", "phone", True)
    refused("units_required", lambda: sh.validate_action(make_action(units=0)))
    refused("units_not_applicable", lambda: sh.validate_action(make_action(
        kind=sh.ActionKind.ROUTINE_STOCKTAKE, units=3)))
    refused("hospital_required", lambda: sh.validate_action(make_action(
        kind=sh.ActionKind.HOSPITAL_NOTIFICATION, units=0, channel="email")))
    refused("unknown_channel", lambda: sh.validate_action(make_action(
        kind=sh.ActionKind.HOSPITAL_NOTIFICATION, units=0,
        hospital_name="General", channel="fax")))
    refused("communication_fields_not_applicable", lambda: sh.validate_action(
        make_action(hospital_name="General")))
    refused("units_out_of_range", lambda: sh.validate_action(make_action(units=-1)))


def test_substitutes_and_universal_cells() -> None:
    assert sh.substitute_groups(ComponentType.RED_CELLS, BloodGroup.O_NEG) == ()
    assert [g.value for g in sh.substitute_groups(ComponentType.RED_CELLS, BloodGroup.A_POS)] == [
        "O-", "O+", "A-"]
    assert [g.value for g in sh.substitute_groups(
        ComponentType.PLASMA, BloodGroup.O_NEG)] == [
        "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"]  # O recipient: all plasma fits
    assert sh.standing(make_assessment()).universal_donor  # O- red cells
    assert not sh.standing(make_assessment(
        component_type=ComponentType.PLASMA)).universal_donor
    assert sh.standing(make_assessment(
        component_type=ComponentType.PLASMA,
        blood_group=BloodGroup.AB_POS)).universal_donor


def test_projection_and_delivery_levels_are_exact() -> None:
    record = make_assessment(available_units=25)  # red, 5/2 days
    assert sh.projected_units(record, Fraction(1)) == Fraction(15)
    assert sh.projected_units(record, Fraction(7, 2)) == Fraction(-10)
    assert sh.standing(record).units_after_one_day == Fraction(15)
    refused("implausible_projection_days",
            lambda: sh.projected_units(record, Fraction(-1)))
    assert sh.cover_after_delivery(record, 25) == Fraction(5)
    # Raw green after delivery, but red steps down only to amber.
    assert sh.level_after_delivery(record, 175) is sh.AlertLevel.AMBER
    assert sh.level_after_delivery(record, 0) is sh.AlertLevel.RED
    refused("added_units_out_of_range",
            lambda: sh.cover_after_delivery(record, -1))


def test_transfer_plan_allocates_donor_surplus_only() -> None:
    recipient = sh.standing(make_assessment(available_units=20))  # red, needs 30
    north = sh.standing(make_assessment(
        "SH-N", site_name="North", available_units=75))  # surplus 25
    east = sh.standing(make_assessment(
        "SH-E", site_name="East", available_units=60,
        blood_group=BloodGroup.A_POS))  # A+ cannot supply O- red cells
    west = sh.standing(make_assessment(
        "SH-W", site_name="West", available_units=55))  # surplus 5
    same_site = sh.standing(make_assessment("SH-S", available_units=500))
    plan = sh.plan_transfer(recipient, (west, east, same_site, north))
    assert [(offer.site_name, offer.units) for offer in plan.offers] == [
        ("North", 25), ("West", 5)]
    assert plan.needed_units == 30 and plan.offered_units == 30
    assert plan.closes_gap and plan.remaining_gap == 0
    # Delivery to raw green still steps red down only to amber.
    assert plan.resulting_level is sh.AlertLevel.AMBER
    short = sh.plan_transfer(recipient, (west,))
    assert short.remaining_gap == 25 and not short.closes_gap
    assert short.resulting_level is sh.AlertLevel.RED
    green = sh.plan_transfer(sh.standing(make_assessment(available_units=80)), (north,))
    assert green.needed_units == 0 and green.offers == () and green.closes_gap
    refused("transfer_component_mismatch", lambda: sh.plan_transfer(recipient, (
        sh.standing(make_assessment(
            "SH-P", site_name="North",
            component_type=ComponentType.PLATELETS)),)))
