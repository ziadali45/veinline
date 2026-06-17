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
