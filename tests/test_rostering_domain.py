"""Rostering domain: exact rules, coverage, fairness, violations."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction

import pytest

from conftest import refused
from rostering_helpers import (
    competent_standings,
    make_bundle,
    make_roster,
    make_shift,
    make_staff_map,
    moment,
)
from veinline.competency import StandingStatus
from veinline.rostering import (
    RosterAssignment,
    RosterBundle,
    ShiftRequirement,
    StaffAvailability,
    WorkingTimeRules,
    evaluate_roster,
    is_night_shift,
    night_date,
    night_minutes,
    shift_minutes,
    validate_bundle,
    validate_rules,
)


def codes(bundle: RosterBundle, staff: dict | None = None,
          standings: dict | None = None) -> list[str]:
    verdict = evaluate_roster(bundle, make_staff_map() if staff is None else staff,
                              competent_standings(bundle) if standings is None else standings)
    return [item.code for item in verdict.violations]


def series(count: int, start_hour: int, end_hour: int, *,
           rules: WorkingTimeRules | None = None) -> RosterBundle:
    """One person on ``count`` consecutive daily shifts from Monday."""
    shifts, requirements, assignments = [], [], []
    for index in range(count):
        shift_id = f"S-{index + 1}"
        start = moment(28, start_hour) + timedelta(days=index)
        end = moment(28, end_hour) + timedelta(days=index)
        if end <= start:
            end += timedelta(days=1)
        shifts.append(make_shift(shift_id, start, end))
        requirements.append(ShiftRequirement("ROS-1", shift_id, "COMP-TEST", 1))
        assignments.append(RosterAssignment(f"ROS-1-A{index + 1:03d}", "ROS-1",
                                            shift_id, "STF-1", "COMP-TEST"))
    roster = make_roster(rules=rules or WorkingTimeRules())
    wide = StaffAvailability("ROS-1", "STF-1", moment(28, 0), moment(31, 0)
                             + timedelta(days=7))
    return make_bundle(roster=roster, shifts=tuple(shifts),
                       requirements=tuple(requirements), availability=(wide,),
                       assignments=tuple(assignments))


def test_feasible_roster_exact_coverage_and_load() -> None:
    bundle = validate_bundle(make_bundle())
    verdict = evaluate_roster(bundle, make_staff_map(), competent_standings(bundle))
    assert verdict.feasible and verdict.violations == ()
    assert verdict.coverage == Fraction(1) and verdict.filled_slots == 1
    assert verdict.staff_loads[0].minutes == 720
    assert verdict.fairness.variance_minutes == Fraction(0)
    assert verdict.shift_coverage[0].coverage == Fraction(1)


def test_validation_normalises_and_bounds_rules() -> None:
    cleaned = validate_bundle(make_bundle(
        roster=make_roster(roster_id=" ROS-1 ", name=" Week ")))
    assert (cleaned.roster.roster_id, cleaned.roster.name) == ("ROS-1", "Week")
    for field, value in (("max_weekly_minutes", 59), ("min_rest_minutes", -1),
                         ("max_shift_minutes", 1441), ("max_night_shifts_per_week", 8),
                         ("max_consecutive_nights", 15), ("max_consecutive_days", 0)):
        refused(f"{field}_out_of_range",
                lambda field=field, value=value: validate_rules(
                    replace(WorkingTimeRules(), **{field: value})))
    assert validate_rules(WorkingTimeRules(max_night_shifts_per_week=0))


@pytest.mark.parametrize(("overrides", "code"), [
    ({"roster": make_roster(ends_on=date(2026, 12, 27))}, "roster_period_inverted"),
    ({"roster": make_roster(ends_on=date(2028, 1, 1))}, "roster_period_too_long"),
    ({"shifts": ()}, "no_shifts"),
    ({"requirements": ()}, "no_requirements"),
    ({"shifts": (make_shift(), make_shift())}, "duplicate_shift"),
    ({"requirements": (ShiftRequirement("ROS-1", "DAY-1", "COMP-TEST", 1),) * 2},
     "duplicate_requirement"),
    ({"shifts": (make_shift(), make_shift("DAY-2", moment(29, 7), moment(29, 19)))},
     "shift_without_requirement"),
    ({"requirements": (ShiftRequirement("ROS-1", "DAY-9", "COMP-TEST", 1),)},
     "unknown_shift"),
    ({"requirements": (ShiftRequirement("ROS-1", "DAY-1", "COMP-TEST", 0),)},
     "required_count_out_of_range"),
    ({"availability": (StaffAvailability("ROS-1", "STF-1", moment(28, 0),
                                         moment(29, 0)),) * 2},
     "duplicate_availability"),
])
def test_bundle_refuses_unusable_shapes(overrides: dict, code: str) -> None:
    refused(code, lambda: validate_bundle(make_bundle(**overrides)))


def test_shift_windows_must_be_exact_and_inside_the_period() -> None:
    naive = make_shift(end=moment(28, 19).replace(tzinfo=None))
    refused("naive_datetime", lambda: validate_bundle(make_bundle(shifts=(naive,))))
    seconds = make_shift(end=moment(28, 19).replace(second=30))
    refused("sub_minute_time", lambda: validate_bundle(make_bundle(shifts=(seconds,))))
    inverted = make_shift(start=moment(28, 19), end=moment(28, 7))
    refused("window_inverted", lambda: validate_bundle(make_bundle(shifts=(inverted,))))
    over_day = make_shift(start=moment(28, 0), end=moment(29, 0, 1))
    refused("shift_too_long_input",
            lambda: validate_bundle(make_bundle(shifts=(over_day,))))
    early = make_shift(start=moment(27, 7), end=moment(27, 19))
    refused("shift_outside_roster", lambda: validate_bundle(make_bundle(shifts=(early,))))
    alien = replace(make_shift(), roster_id="ROS-2")
    refused("roster_mismatch", lambda: validate_bundle(make_bundle(shifts=(alien,))))


def test_night_window_arithmetic_is_exact() -> None:
    night = make_shift("N-1", moment(28, 19), moment(29, 7))
    assert (shift_minutes(night), night_minutes(night)) == (720, 420)
    assert is_night_shift(night) and night_date(night) == date(2026, 12, 28)
    early = make_shift("N-2", moment(29, 0), moment(29, 6))
    assert night_minutes(early) == 360 and night_date(early) == date(2026, 12, 28)
    brief = make_shift("N-3", moment(28, 22), moment(28, 23, 30))
    assert night_minutes(brief) == 30 and not is_night_shift(brief)
    assert night_date(brief) is None
    exact = make_shift("N-4", moment(28, 22), moment(29, 0))
    assert night_minutes(exact) == 60 and is_night_shift(exact)


def test_coverage_violations_cap_filled_slots() -> None:
    short = make_bundle(requirements=(
        ShiftRequirement("ROS-1", "DAY-1", "COMP-TEST", 2),))
    verdict = evaluate_roster(short, make_staff_map(), competent_standings(short))
    assert verdict.coverage == Fraction(1, 2)
    assert [item.code for item in verdict.violations] == ["understaffed"]
    extra = RosterAssignment("ROS-1-A002", "ROS-1", "DAY-1", "STF-2", "COMP-TEST")
    over = make_bundle(assignments=(*make_bundle().assignments, extra),
                       availability=(*make_bundle().availability,
                                     StaffAvailability("ROS-1", "STF-2", moment(28, 0),
                                                       moment(29, 0))))
    verdict = evaluate_roster(over, make_staff_map("STF-1", "STF-2"),
                              competent_standings(over))
    assert verdict.coverage == 1 and verdict.assigned_slots == 2
    assert [item.code for item in verdict.violations] == ["overstaffed"]
    repeated = make_bundle(assignments=make_bundle().assignments * 2)
    assert codes(repeated) == ["duplicate_assignment"]
    unrequired = make_bundle(assignments=(
        *make_bundle().assignments,
        RosterAssignment("ROS-1-A009", "ROS-1", "DAY-1", "STF-1", "COMP-QC")))
    assert codes(unrequired) == ["unrequired_competency"]


def test_person_violations_name_the_blocker() -> None:
    assert codes(make_bundle(availability=())) == ["unavailable"]
    assert codes(make_bundle(), make_staff_map(inactive="STF-1")) == ["staff_inactive"]
    expired = {("STF-1", "COMP-TEST", "DAY-1"): StandingStatus.EXPIRED}
    assert codes(make_bundle(), standings=expired) == ["competency_expired"]
    assert codes(make_bundle(), standings={}) == ["competency_untrained"]
    assert codes(make_bundle(), staff={}) == ["unknown_staff"]
    split = make_bundle(availability=(
        StaffAvailability("ROS-1", "STF-1", moment(28, 0), moment(28, 12)),
        StaffAvailability("ROS-1", "STF-1", moment(28, 12), moment(29, 0))))
    assert codes(split) == []


def test_fairness_counts_available_but_unassigned_at_zero() -> None:
    bundle = make_bundle(availability=(*make_bundle().availability,
                                       StaffAvailability("ROS-1", "STF-2",
                                                         moment(28, 0), moment(29, 0))))
    verdict = evaluate_roster(bundle, make_staff_map("STF-1", "STF-2"),
                              competent_standings(bundle))
    fairness = verdict.fairness
    assert fairness.staff_count == 2 and fairness.mean_minutes == Fraction(360)
    assert fairness.variance_minutes == Fraction(129600)
    assert (fairness.min_minutes, fairness.max_minutes, fairness.range_minutes) == (0, 720, 720)
    empty = evaluate_roster(make_bundle(availability=(), assignments=()),
                            make_staff_map(), {})
    assert empty.fairness.variance_minutes == 0 and empty.coverage == 0


def test_rest_and_overlap_boundaries() -> None:
    rules = WorkingTimeRules(max_shift_minutes=600)
    assert codes(make_bundle(roster=make_roster(rules=rules))) == ["shift_too_long"]
    day = series(2, 7, 19)
    assert codes(day) == []
    tight_shifts = (day.shifts[0], make_shift("S-2", moment(29, 5, 59), moment(29, 17, 59)))
    tight = replace(day, shifts=tight_shifts)
    assert codes(tight) == ["insufficient_rest"]
    exact_rest = replace(day, shifts=(day.shifts[0],
                                      make_shift("S-2", moment(29, 6), moment(29, 18))))
    assert codes(exact_rest) == []
    overlapping = replace(day, shifts=(day.shifts[0],
                                       make_shift("S-2", moment(28, 18), moment(29, 6))))
    assert codes(overlapping) == ["overlapping_shifts"]


def test_weekly_hours_split_at_the_iso_week_boundary() -> None:
    roster = make_roster(starts_on=date(2026, 12, 27),
                         rules=WorkingTimeRules(max_weekly_minutes=400))
    shift = make_shift("N-1", moment(27, 19), moment(28, 7))
    bundle = make_bundle(
        roster=roster, shifts=(shift,),
        requirements=(ShiftRequirement("ROS-1", "N-1", "COMP-TEST", 1),),
        availability=(StaffAvailability("ROS-1", "STF-1", moment(27, 0), moment(29, 0)),),
        assignments=(RosterAssignment("ROS-1-A001", "ROS-1", "N-1", "STF-1", "COMP-TEST"),))
    verdict = evaluate_roster(bundle, make_staff_map(), competent_standings(bundle))
    assert [item.code for item in verdict.violations] == ["weekly_hours_exceeded"]
    assert "420 minutes" in verdict.violations[0].message
    assert codes(series(4, 7, 19)) == []


def test_night_and_consecutive_limits() -> None:
    nights = series(4, 19, 7)
    assert codes(nights) == ["night_shifts_exceeded", "consecutive_nights_exceeded"]
    verdict = evaluate_roster(nights, make_staff_map(), competent_standings(nights))
    assert verdict.staff_loads[0].night_shifts == 4
    assert verdict.staff_loads[0].night_minutes == 4 * 420
    week = series(7, 7, 15, rules=WorkingTimeRules(max_weekly_minutes=10080))
    assert codes(week) == ["consecutive_days_exceeded"]
    assert codes(series(3, 19, 7)) == []
