"""Roster feasibility evaluation: named violations and the verdict.

Coverage, availability, competency standing, and working-time limits
are judged together; every breach is reported once, never refused.
Violations are ordered coverage first, then per-person standing and
availability, then working-time limits, so reports read stably.
Competency is judged on each shift's start date; a missing standing
reads as untrained, never as competent by silence.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction

from veinline import rostering_coverage as cov
from veinline.competency import StaffMember, StandingStatus
from veinline.rostering_model import RosterBundle, RosterShift, WorkingTimeRules, shift_minutes
from veinline.timeutil import elapsed_minutes

Standings = Mapping[tuple[str, str, str], StandingStatus]
Slots = tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class RosterEvaluation:
    feasible: bool
    violations: tuple[cov.Violation, ...]
    coverage: Fraction
    required_slots: int
    filled_slots: int
    assigned_slots: int
    requirement_coverage: tuple[cov.RequirementCoverage, ...]
    shift_coverage: tuple[cov.ShiftCoverage, ...]
    staff_loads: tuple[cov.StaffLoad, ...]
    fairness: cov.Fairness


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


def _record(found: list[cov.Violation], code: str, message: str, *, staff_id: str = "",
            shift_id: str = "", competency_id: str = "") -> None:
    """Append a violation, located by whichever ids the breach names."""
    found.append(cov.Violation(code, message, staff_id, shift_id, competency_id))


def _coverage_violations(
    found: list[cov.Violation], bundle: RosterBundle,
    rows: tuple[cov.RequirementCoverage, ...], slots: Slots,
) -> None:
    for row in rows:
        if row.assigned_count != row.required_count:
            code = "understaffed" if row.assigned_count < row.required_count else "overstaffed"
            _record(found, code,
                    f"shift {row.shift_id} needs {row.required_count} x {row.competency_id},"
                    f" {row.assigned_count} assigned",
                    shift_id=row.shift_id, competency_id=row.competency_id)
    counts = Counter((item.shift_id, item.staff_id, item.competency_id)
                     for item in bundle.assignments)
    for (shift_id, staff_id, skill), count in sorted(counts.items()):
        if count > 1:
            _record(found, "duplicate_assignment",
                    f"{staff_id} is assigned {count} times to {skill} on {shift_id}",
                    staff_id=staff_id, shift_id=shift_id, competency_id=skill)
    required = {(item.shift_id, item.competency_id) for item in bundle.requirements}
    for assigned_shift, assigned_staff, assigned_skill in slots:
        if (assigned_shift, assigned_skill) not in required:
            _record(found, "unrequired_competency",
                    f"shift {assigned_shift} does not require {assigned_skill}",
                    staff_id=assigned_staff, shift_id=assigned_shift,
                    competency_id=assigned_skill)


def _person_violations(
    found: list[cov.Violation], bundle: RosterBundle, slots: Slots,
    staff: Mapping[str, StaffMember], standings: Standings,
) -> None:
    by_id = cov.shift_map(bundle)
    checked_pairs: set[tuple[str, str]] = set()
    for shift_id, staff_id, skill in slots:
        member = staff.get(staff_id)
        if member is None:
            _record(found, "unknown_staff", f"staff {staff_id} is not registered",
                    staff_id=staff_id, shift_id=shift_id, competency_id=skill)
            continue
        if (staff_id, shift_id) not in checked_pairs:
            checked_pairs.add((staff_id, shift_id))
            if not member.active:
                _record(found, "staff_inactive", f"{staff_id} is inactive",
                        staff_id=staff_id, shift_id=shift_id)
            if not _is_available(bundle, staff_id, by_id[shift_id]):
                _record(found, "unavailable",
                    f"{staff_id} declared no availability covering {shift_id}",
                    staff_id=staff_id, shift_id=shift_id)
        status = standings.get((staff_id, skill, shift_id), StandingStatus.UNTRAINED)
        if not status.is_current:
            _record(found, f"competency_{status.value}",
                    f"{staff_id} is {status.value} in {skill} on"
                    f" {by_id[shift_id].starts_at.date().isoformat()}",
                    staff_id=staff_id, shift_id=shift_id, competency_id=skill)


def _iso_week(day: date) -> tuple[int, int]:
    """The (ISO year, ISO week) a calendar date belongs to."""
    iso = day.isocalendar()
    return iso.year, iso.week


def _weekly_minutes(shifts: tuple[RosterShift, ...]) -> dict[tuple[int, int], int]:
    """Minutes per ISO week, splitting shifts at midnight exactly."""
    totals: dict[tuple[int, int], int] = {}
    for worked in shifts:
        cursor = worked.starts_at
        while cursor < worked.ends_at:
            midnight = datetime.combine(cursor.date() + timedelta(days=1),
                                        time.min, tzinfo=timezone.utc)
            segment_end = min(worked.ends_at, midnight)
            key = _iso_week(cursor.date())
            totals[key] = totals.get(key, 0) + elapsed_minutes(cursor, segment_end)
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
    found: list[cov.Violation], staff_id: str,
    shifts: tuple[RosterShift, ...], rules: WorkingTimeRules,
) -> None:
    for (year, week), minutes in sorted(_weekly_minutes(shifts).items()):
        if minutes > rules.max_weekly_minutes:
            _record(found, "weekly_hours_exceeded",
                f"{staff_id} works {minutes} minutes in ISO week {year}-W{week:02d},"
                f" over {rules.max_weekly_minutes}", staff_id=staff_id)
    nights = [day for shift in shifts if (day := cov.night_date(shift)) is not None]
    per_week = Counter(_iso_week(day) for day in nights)
    for (year, week), count in sorted(per_week.items()):
        if count > rules.max_night_shifts_per_week:
            _record(found, "night_shifts_exceeded",
                f"{staff_id} works {count} night shifts in ISO week"
                f" {year}-W{week:02d}, over {rules.max_night_shifts_per_week}",
                staff_id=staff_id)
    for breach_code, days, limit, label in (
            ("consecutive_nights_exceeded", set(nights),
             rules.max_consecutive_nights, "night shifts"),
            ("consecutive_days_exceeded",
             {shift.starts_at.date() for shift in shifts},
             rules.max_consecutive_days, "working days")):
        for first, last, length in _long_runs(days, limit):
            _record(found, breach_code,
                f"{staff_id} works {length} consecutive {label}"
                f" {first.isoformat()} to {last.isoformat()}, over {limit}",
                staff_id=staff_id)


def _working_time_violations(found: list[cov.Violation], bundle: RosterBundle) -> None:
    rules = bundle.roster.rules
    for staff_id, shifts in sorted(cov.staff_shifts(bundle).items()):
        latest: RosterShift | None = None
        for shift in shifts:
            minutes = shift_minutes(shift)
            if minutes > rules.max_shift_minutes:
                _record(found, "shift_too_long",
                    f"{staff_id} works {minutes} minutes on {shift.shift_id},"
                    f" over the {rules.max_shift_minutes} minute limit",
                    staff_id=staff_id, shift_id=shift.shift_id)
            if latest is not None and shift.starts_at < latest.ends_at:
                _record(found, "overlapping_shifts",
                    f"{staff_id} is on {latest.shift_id} and {shift.shift_id} at once",
                    staff_id=staff_id, shift_id=shift.shift_id)
            elif latest is not None:
                rest = elapsed_minutes(latest.ends_at, shift.starts_at)
                if rest < rules.min_rest_minutes:
                    _record(found, "insufficient_rest",
                        f"{staff_id} rests {rest} minutes between {latest.shift_id}"
                        f" and {shift.shift_id}, under {rules.min_rest_minutes}",
                        staff_id=staff_id, shift_id=shift.shift_id)
            if latest is None or shift.ends_at > latest.ends_at:
                latest = shift
        _limit_violations(found, staff_id, shifts, rules)


def evaluate_roster(
    bundle: RosterBundle, staff: Mapping[str, StaffMember], standings: Standings,
) -> RosterEvaluation:
    """Judge a validated bundle whole; every breach is named once.

    ``standings`` keys are (staff, competency, shift) with the
    competency status on that shift's start date; a missing entry
    reads as untrained, never as competent by silence.
    """
    rows = cov.requirement_coverage(bundle)
    slots = tuple(sorted(cov.distinct_slots(bundle)))
    collected: list[cov.Violation] = []
    _coverage_violations(collected, bundle, rows, slots)
    _person_violations(collected, bundle, slots, staff, standings)
    _working_time_violations(collected, bundle)
    violations = tuple(collected)
    required = sum(row.required_count for row in rows)
    filled = sum(row.filled_count for row in rows)
    loads = cov.staff_loads(bundle)
    return RosterEvaluation(
        not violations, violations, Fraction(filled, required), required, filled,
        sum(row.assigned_count for row in rows), rows, cov.shift_coverage(rows),
        loads, cov.fairness_of(loads))
