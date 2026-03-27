"""Workforce rostering: shifts, skills, availability, working time.

A roster records one planning period: shifts requiring stated numbers
of named-competency holders, declared availability windows, and the
planner's assignments. Infeasibility (understaffing, unavailability,
lapsed competency, working-time breaches) is reported as named
violations, never refused at recording; only unusable input is.
Arithmetic is exact: whole minutes (sub-minute times refused),
``Fraction`` coverage and fairness variance, and a night shift holds
at least sixty minutes inside 23:00-06:00 UTC. Competency standing
is judged on each shift's start date through the competency ledger.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction

from veinline.competency import StaffMember, StandingStatus
from veinline.rostering_coverage import (
    NIGHT_SHIFT_MINUTES,
    Fairness,
    RequirementCoverage,
    ShiftCoverage,
    StaffLoad,
    Violation,
    distinct_slots,
    fairness_of,
    is_night_shift,
    night_date,
    night_minutes,
    requirement_coverage,
    shift_coverage,
    shift_map,
    staff_loads,
    staff_shifts,
)
from veinline.rostering_model import (
    MAX_ROSTER_DAYS,
    MAX_SHIFT_MINUTES,
    Roster,
    RosterAssignment,
    RosterBundle,
    RosterShift,
    ShiftRequirement,
    StaffAvailability,
    WorkingTimeRules,
    shift_minutes,
    validate_bundle,
    validate_rules,
)

__all__ = [
    "MAX_ROSTER_DAYS", "MAX_SHIFT_MINUTES", "NIGHT_SHIFT_MINUTES", "Fairness",
    "RequirementCoverage", "Roster", "RosterAssignment", "RosterBundle", "RosterEvaluation",
    "RosterShift", "ShiftCoverage", "ShiftRequirement", "StaffAvailability", "StaffLoad",
    "Violation", "WorkingTimeRules", "evaluate_roster", "fairness_of", "is_night_shift",
    "night_date", "night_minutes", "requirement_coverage", "shift_coverage", "shift_minutes",
    "staff_loads", "validate_bundle", "validate_rules",
]


@dataclass(frozen=True)
class RosterEvaluation:
    feasible: bool
    violations: tuple[Violation, ...]
    coverage: Fraction
    required_slots: int
    filled_slots: int
    assigned_slots: int
    requirement_coverage: tuple[RequirementCoverage, ...]
    shift_coverage: tuple[ShiftCoverage, ...]
    staff_loads: tuple[StaffLoad, ...]
    fairness: Fairness


def _is_available(bundle: RosterBundle, staff_id: str, shift: RosterShift) -> bool:
    """True when merged availability windows wholly contain the shift."""
    windows = sorted((item.starts_at, item.ends_at) for item in bundle.availability
                     if item.staff_id == staff_id)
    merged: list[list[datetime]] = []
    for start, end in windows:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return any(start <= shift.starts_at and shift.ends_at <= end
               for start, end in merged)


def _record(found: list[Violation], code: str, message: str,
            where: tuple[str, str, str] = ("", "", "")) -> None:
    """Append a violation located at (staff, shift, competency)."""
    found.append(Violation(code, message, *where))


def _coverage_violations(
    found: list[Violation], bundle: RosterBundle,
    rows: tuple[RequirementCoverage, ...],
) -> None:
    for row in rows:
        if row.assigned_count != row.required_count:
            code = "understaffed" if row.assigned_count < row.required_count else "overstaffed"
            _record(found, code,
                    f"shift {row.shift_id} needs {row.required_count} x {row.competency_id},"
                    f" {row.assigned_count} assigned",
                    ("", row.shift_id, row.competency_id))
    counts: dict[tuple[str, str, str], int] = {}
    for item in bundle.assignments:
        slot = (item.shift_id, item.staff_id, item.competency_id)
        counts[slot] = counts.get(slot, 0) + 1
    for (shift_id, staff_id, skill), count in sorted(counts.items()):
        where = (staff_id, shift_id, skill)
        if count > 1:
            _record(found, "duplicate_assignment",
                    f"{staff_id} is assigned {count} times to {skill} on {shift_id}",
                    where)
    required = {(item.shift_id, item.competency_id) for item in bundle.requirements}
    for shift_id, staff_id, skill in sorted(distinct_slots(bundle)):
        where = (staff_id, shift_id, skill)
        if (shift_id, skill) not in required:
            _record(found, "unrequired_competency",
                f"shift {shift_id} does not require {skill}",
                where)


def _person_violations(
    found: list[Violation], bundle: RosterBundle,
    staff: Mapping[str, StaffMember],
    standings: Mapping[tuple[str, str, str], StandingStatus],
) -> None:
    shifts = shift_map(bundle)
    checked_pairs: set[tuple[str, str]] = set()
    for shift_id, staff_id, skill in sorted(distinct_slots(bundle)):
        where = (staff_id, shift_id, skill)
        member = staff.get(staff_id)
        if member is None:
            _record(found, "unknown_staff", f"staff {staff_id} is not registered",
                                   where)
            continue
        if (staff_id, shift_id) not in checked_pairs:
            checked_pairs.add((staff_id, shift_id))
            if not member.active:
                _record(found, "staff_inactive", f"{staff_id} is inactive",
                                       (staff_id, shift_id, ""))
            if not _is_available(bundle, staff_id, shifts[shift_id]):
                _record(found, "unavailable",
                    f"{staff_id} declared no availability covering {shift_id}",
                    (staff_id, shift_id, ""))
        status = standings.get((staff_id, skill, shift_id), StandingStatus.UNTRAINED)
        if not status.is_current:
            _record(found, f"competency_{status.value}",
                f"{staff_id} is {status.value} in {skill} on"
                f" {shifts[shift_id].starts_at.date().isoformat()}",
                where)


def _weekly_minutes(shifts: tuple[RosterShift, ...]) -> dict[tuple[int, int], int]:
    """Minutes per ISO week, splitting shifts at midnight exactly."""
    totals: dict[tuple[int, int], int] = {}
    for shift in shifts:
        cursor = shift.starts_at
        while cursor < shift.ends_at:
            midnight = datetime.combine(cursor.date() + timedelta(days=1),
                                        time.min, tzinfo=timezone.utc)
            segment_end = min(shift.ends_at, midnight)
            iso = cursor.date().isocalendar()
            key = (iso.year, iso.week)
            totals[key] = totals.get(key, 0) + int(
                (segment_end - cursor).total_seconds()) // 60
            cursor = segment_end
    return totals


def _long_runs(days: set[date], limit: int) -> list[tuple[date, date, int]]:
    runs: list[tuple[date, date, int]] = []
    ordered = sorted(days)
    for day in ordered:
        if runs and day == runs[-1][1] + timedelta(days=1):
            runs[-1] = (runs[-1][0], day, runs[-1][2] + 1)
        else:
            runs.append((day, day, 1))
    return [run for run in runs if run[2] > limit]


def _limit_violations(
    found: list[Violation], staff_id: str,
    shifts: tuple[RosterShift, ...], rules: WorkingTimeRules,
) -> None:
    for (year, week), minutes in sorted(_weekly_minutes(shifts).items()):
        if minutes > rules.max_weekly_minutes:
            _record(found, "weekly_hours_exceeded",
                f"{staff_id} works {minutes} minutes in ISO week {year}-W{week:02d},"
                f" over {rules.max_weekly_minutes}", (staff_id, "", ""))
    nights = [day for shift in shifts if (day := night_date(shift)) is not None]
    per_week: dict[tuple[int, int], int] = {}
    for day in nights:
        iso = day.isocalendar()
        per_week[(iso.year, iso.week)] = per_week.get((iso.year, iso.week), 0) + 1
    for (year, week), count in sorted(per_week.items()):
        if count > rules.max_night_shifts_per_week:
            _record(found, "night_shifts_exceeded",
                f"{staff_id} works {count} night shifts in ISO week"
                f" {year}-W{week:02d}, over {rules.max_night_shifts_per_week}",
                (staff_id, "", ""))
    for code, days, limit, label in (
            ("consecutive_nights_exceeded", set(nights),
             rules.max_consecutive_nights, "night shifts"),
            ("consecutive_days_exceeded",
             {shift.starts_at.date() for shift in shifts},
             rules.max_consecutive_days, "working days")):
        for first, last, length in _long_runs(days, limit):
            _record(found, code,
                f"{staff_id} works {length} consecutive {label}"
                f" {first.isoformat()} to {last.isoformat()}, over {limit}",
                (staff_id, "", ""))


def _working_time_violations(found: list[Violation], bundle: RosterBundle) -> None:
    rules = bundle.roster.rules
    for staff_id, shifts in sorted(staff_shifts(bundle).items()):
        latest: RosterShift | None = None
        for shift in shifts:
            shift_where = (staff_id, shift.shift_id, "")
            minutes = shift_minutes(shift)
            if minutes > rules.max_shift_minutes:
                _record(found, "shift_too_long",
                    f"{staff_id} works {minutes} minutes on {shift.shift_id},"
                    f" over the {rules.max_shift_minutes} minute limit",
                    shift_where)
            if latest is not None and shift.starts_at < latest.ends_at:
                _record(found, "overlapping_shifts",
                    f"{staff_id} is on {latest.shift_id} and {shift.shift_id} at once",
                    shift_where)
            elif latest is not None:
                rest = int((shift.starts_at - latest.ends_at).total_seconds()) // 60
                if rest < rules.min_rest_minutes:
                    _record(found, "insufficient_rest",
                        f"{staff_id} rests {rest} minutes between {latest.shift_id}"
                        f" and {shift.shift_id}, under {rules.min_rest_minutes}",
                        shift_where)
            if latest is None or shift.ends_at > latest.ends_at:
                latest = shift
        _limit_violations(found, staff_id, shifts, rules)

def evaluate_roster(
    bundle: RosterBundle, staff: Mapping[str, StaffMember],
    standings: Mapping[tuple[str, str, str], StandingStatus],
) -> RosterEvaluation:
    """Judge a validated bundle whole; every breach is named once.

    ``standings`` keys are (staff, competency, shift) with the
    competency status on that shift's start date; a missing entry
    reads as untrained, never as competent by silence.
    """
    rows = requirement_coverage(bundle)
    collected: list[Violation] = []
    _coverage_violations(collected, bundle, rows)
    _person_violations(collected, bundle, staff, standings)
    _working_time_violations(collected, bundle)
    violations = tuple(collected)
    required = sum(row.required_count for row in rows)
    filled = sum(row.filled_count for row in rows)
    loads = staff_loads(bundle)
    return RosterEvaluation(
        not violations, violations, Fraction(filled, required), required, filled,
        sum(row.assigned_count for row in rows), rows, shift_coverage(rows),
        loads, fairness_of(loads))
