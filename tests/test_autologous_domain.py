"""Autologous predeposit schedule and haemoglobin gate boundaries."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

import pytest

from veinline import autologous as au
from veinline.errors import VeinlineError


def programme(units: int = 3, enrolled: date = date(2026, 12, 1),
              surgery: date = date(2027, 1, 15)) -> au.AutologousProgramme:
    return au.AutologousProgramme(
        programme_id="AP-1", patient_ref="PAT-9", surgery_on=surgery,
        units_requested=units, enrolled_on=enrolled)


def test_latest_first_schedule_spaces_weekly_and_ends_72h_before() -> None:
    plan = au.plan_schedule(programme())
    assert plan.feasible and plan.reason_codes == ()
    assert [slot.donate_on for slot in plan.slots] == [
        date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 12)]
    assert [slot.sequence for slot in plan.slots] == [1, 2, 3]
    assert plan.latest_start_on == date(2026, 12, 29)
    assert all(slot.unit_expires_on >= date(2027, 1, 15) for slot in plan.slots)


def test_enrolling_too_late_is_infeasible_with_named_reason() -> None:
    plan = au.plan_schedule(programme(enrolled=date(2027, 1, 1)))
    assert not plan.feasible
    assert plan.reason_codes == ("insufficient_time_before_surgery",)


def test_four_units_still_in_date_but_shelf_life_bounds_the_plan() -> None:
    plan = au.plan_schedule(programme(units=4, enrolled=date(2026, 11, 1)))
    assert plan.feasible
    assert plan.slots[0].donate_on == date(2026, 12, 22)
    assert plan.slots[0].unit_expires_on == date(2027, 2, 2)


@pytest.mark.parametrize("units", [0, 5])
def test_units_outside_programme_cap_refused(units: int) -> None:
    with pytest.raises(VeinlineError) as caught:
        au.validate_programme(programme(units=units))
    assert caught.value.code == "autologous_units_out_of_range"


def test_surgery_must_follow_enrolment() -> None:
    with pytest.raises(VeinlineError) as caught:
        au.validate_programme(programme(enrolled=date(2027, 1, 15)))
    assert caught.value.code == "autologous_surgery_not_after_enrolment"


def test_haemoglobin_gate_is_exact_at_the_floor() -> None:
    assert au.haemoglobin_allows(Fraction(110))
    assert not au.haemoglobin_allows(Fraction(219, 2))


def banked(count: int = 2) -> tuple[au.AutologousUnit, ...]:
    units: list[au.AutologousUnit] = []
    for index, day in enumerate(
            [date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 12)][:count]):
        units.append(au.bank_unit(
            f"AU-{index + 1}", programme(), donated_on=day,
            haemoglobin_g_l=Fraction(128), existing=tuple(units)))
    return tuple(units)


def test_bank_unit_enforces_interval_window_and_haemoglobin() -> None:
    first = banked(1)
    assert first[0].expires_on == date(2027, 2, 9)
    cases = [
        (date(2027, 1, 2), Fraction(128), "autologous_interval_too_short"),
        (date(2027, 1, 13), Fraction(128),
         "autologous_donation_too_close_to_surgery"),
        (date(2027, 1, 5), Fraction(105),
         "autologous_haemoglobin_below_floor"),
    ]
    for day, hb, code in cases:
        with pytest.raises(VeinlineError) as caught:
            au.bank_unit("AU-2", programme(), donated_on=day,
                         haemoglobin_g_l=hb, existing=first)
        assert caught.value.code == code


def test_bank_unit_refuses_beyond_requested_and_inactive() -> None:
    with pytest.raises(VeinlineError) as caught:
        au.bank_unit("AU-4", programme(), donated_on=date(2027, 1, 12),
                     haemoglobin_g_l=Fraction(128), existing=banked(3))
    assert caught.value.code == "autologous_units_complete"


def test_unit_exits_are_terminal_and_expiry_is_exact() -> None:
    unit = banked(1)[0]
    given = au.transition(unit, au.UnitStatus.TRANSFUSED, on=date(2027, 1, 15))
    assert given.status is au.UnitStatus.TRANSFUSED
    with pytest.raises(VeinlineError) as caught:
        au.transition(given, au.UnitStatus.DISCARDED, on=date(2027, 1, 16))
    assert caught.value.code == "autologous_unit_transition_refused"
    with pytest.raises(VeinlineError) as caught:
        au.transition(unit, au.UnitStatus.TRANSFUSED, on=date(2027, 2, 10))
    assert caught.value.code == "autologous_unit_expired"
    with pytest.raises(VeinlineError) as caught:
        au.transition(unit, au.UnitStatus.EXPIRED, on=date(2027, 2, 9))
    assert caught.value.code == "autologous_unit_not_expired"


def test_postponed_surgery_names_expiring_units_and_shortfall() -> None:
    reserve = au.assess_reserve(programme(), banked(3),
                                surgery_on=date(2027, 2, 20))
    assert (reserve.usable, reserve.expiring_before, reserve.shortfall) == (1, 2, 2)
    assert reserve.reason_codes == (
        "units_expire_before_surgery", "reserve_shortfall")
    on_time = au.assess_reserve(programme(), banked(3),
                                surgery_on=date(2027, 1, 15))
    assert (on_time.usable, on_time.shortfall, on_time.reason_codes) == (3, 0, ())
