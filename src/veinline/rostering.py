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
from typing import TypeVar

from veinline.competency import StaffMember, StandingStatus
from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import require_all_aware
from veinline.validation import cleaned_record, require_identifier, require_int_range, require_text

MAX_ROSTER_DAYS = 366
MAX_SHIFT_MINUTES = 24 * 60


@dataclass(frozen=True)
class WorkingTimeRules:
    """The limits one roster is judged against, in whole minutes."""

    max_weekly_minutes: int = 48 * 60
    min_rest_minutes: int = 11 * 60
    max_shift_minutes: int = 12 * 60
    max_night_shifts_per_week: int = 3
    max_consecutive_nights: int = 3
    max_consecutive_days: int = 6


def validate_rules(rules: WorkingTimeRules) -> WorkingTimeRules:
    """Bound every limit; zero nights means no night work at all."""
    bounds = (
        ("max_weekly_minutes", rules.max_weekly_minutes, 60, 7 * 24 * 60),
        ("min_rest_minutes", rules.min_rest_minutes, 0, 48 * 60),
        ("max_shift_minutes", rules.max_shift_minutes, 30, MAX_SHIFT_MINUTES),
        ("max_night_shifts_per_week", rules.max_night_shifts_per_week, 0, 7),
        ("max_consecutive_nights", rules.max_consecutive_nights, 0, 14),
        ("max_consecutive_days", rules.max_consecutive_days, 1, 14),
    )
    for field, value, low, high in bounds:
        require_int_range(value, field, minimum=low, maximum=high)
    return rules


@dataclass(frozen=True)
class Roster(Noted):
    """One recorded planning period and the rules it is judged by."""

    roster_id: str
    name: str
    starts_on: date
    ends_on: date
    rules: WorkingTimeRules
    actor: str
    created_at: datetime


@dataclass(frozen=True)
class _RosterScoped:
    """A row belonging to one roster; the roster id leads."""

    roster_id: str


@dataclass(frozen=True)
class _ShiftScoped(_RosterScoped):
    shift_id: str


@dataclass(frozen=True)
class RosterShift(_ShiftScoped):
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class ShiftRequirement(_ShiftScoped):
    """How many holders of one competency one shift needs."""
    competency_id: str
    required_count: int


@dataclass(frozen=True)
class StaffAvailability(_RosterScoped):
    """One window a staff member declared themselves available in."""

    staff_id: str
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class RosterAssignment(_ShiftScoped):
    """One planner decision: this person fills this skill slot."""

    assignment_id: str
    staff_id: str
    competency_id: str


@dataclass(frozen=True)
class RosterBundle:
    """Everything recorded for one roster, judged as a whole."""

    roster: Roster
    shifts: tuple[RosterShift, ...]
    requirements: tuple[ShiftRequirement, ...]
    availability: tuple[StaffAvailability, ...]
    assignments: tuple[RosterAssignment, ...]


def _whole_minutes(start: datetime, end: datetime, label: str) -> int:
    """Exact minutes between aware instants; seconds are refused."""
    require_all_aware(start, end, message=f"{label} times must carry a timezone")
    if start.second or start.microsecond or end.second or end.microsecond:
        reject(f"{label} times must be whole minutes", "sub_minute_time")
    if end <= start:
        reject(f"{label} must end after it starts", "window_inverted")
    return int((end - start).total_seconds()) // 60


def shift_minutes(shift: RosterShift) -> int:
    return _whole_minutes(shift.starts_at, shift.ends_at, f"shift {shift.shift_id}")


def validate_bundle(bundle: RosterBundle) -> RosterBundle:
    """Normalise a bundle, refusing only unusable input.

    Feasibility is not judged here: a roster that breaks working-time
    or coverage rules still validates, records, and reports its
    violations. What cannot be recorded is a bundle that does not
    describe a roster at all — no shifts, a shift with no skill
    requirement, references to shifts the bundle never declared.
    """
    # Actor and created_at are stamped by the store from the audited
    # mutation, so a bundle may carry placeholders for both.
    roster = cleaned_record(bundle.roster, roster_id=require_identifier, name=require_text,
                            actor=bundle.roster.actor.strip(),
                            rules=validate_rules(bundle.roster.rules))
    require_all_aware(roster.created_at, message="roster created_at must carry a timezone")
    if roster.ends_on < roster.starts_on:
        reject("roster ends_on must not precede starts_on", "roster_period_inverted")
    if (roster.ends_on - roster.starts_on).days + 1 > MAX_ROSTER_DAYS:
        reject(f"a roster spans at most {MAX_ROSTER_DAYS} days", "roster_period_too_long")
    if not bundle.shifts:
        reject("a roster needs at least one shift", "no_shifts")
    if not bundle.requirements:
        reject("a roster needs at least one skill requirement", "no_requirements")
    shifts = tuple(_validate_shift(roster, shift) for shift in bundle.shifts)
    shift_ids = [shift.shift_id for shift in shifts]
    if len(set(shift_ids)) != len(shift_ids):
        reject("shift identifiers must not repeat within a roster", "duplicate_shift")
    known = set(shift_ids)
    requirements = tuple(_validate_requirement(roster, item, known)
                         for item in bundle.requirements)
    slots = [(item.shift_id, item.competency_id) for item in requirements]
    if len(set(slots)) != len(slots):
        reject("one requirement per shift and competency", "duplicate_requirement")
    unrequired = known - {item.shift_id for item in requirements}
    if unrequired:
        reject(f"shift {sorted(unrequired)[0]} has no skill requirement",
               "shift_without_requirement")
    availability = tuple(_validate_availability(roster, item) for item in bundle.availability)
    windows = [(item.staff_id, item.starts_at, item.ends_at) for item in availability]
    if len(set(windows)) != len(windows):
        reject("an availability window must not repeat", "duplicate_availability")
    assignments = tuple(_validate_assignment(roster, item, known) for item in bundle.assignments)
    return RosterBundle(roster, shifts, requirements, availability, assignments)


def _validate_shift(roster: Roster, shift: RosterShift) -> RosterShift:
    checked_shift = cleaned_record(shift, roster_id=require_identifier,
                                   shift_id=require_identifier)
    if checked_shift.roster_id != roster.roster_id:
        reject(f"shift {checked_shift.shift_id} belongs to another roster", "roster_mismatch")
    minutes = shift_minutes(checked_shift)
    if minutes > MAX_SHIFT_MINUTES:
        reject(f"shift {checked_shift.shift_id} runs {minutes} minutes;"
               " a shift is at most a day", "shift_too_long_input")
    if not roster.starts_on <= checked_shift.starts_at.date() <= roster.ends_on:
        reject(f"shift {checked_shift.shift_id} starts outside the roster period",
               "shift_outside_roster")
    if checked_shift.ends_at.date() > roster.ends_on + timedelta(days=1):
        reject(f"shift {checked_shift.shift_id} ends after the roster period",
               "shift_outside_roster")
    return checked_shift


ScopedT = TypeVar("ScopedT", bound=_RosterScoped)


def _scoped(roster: Roster, item: ScopedT, known: set[str], noun: str,
            **cleaners: object) -> ScopedT:
    """Clean a shift-scoped row and refuse foreign or unknown shifts."""
    cleaned = cleaned_record(item, roster_id=require_identifier, **cleaners)
    if cleaned.roster_id != roster.roster_id or cleaned.shift_id not in known:  # type: ignore[attr-defined]
        reject(f"{noun} names unknown shift {cleaned.shift_id}", "unknown_shift")  # type: ignore[attr-defined]
    return cleaned


def _validate_requirement(
    roster: Roster, item: ShiftRequirement, known: set[str],
) -> ShiftRequirement:
    requirement = _scoped(roster, item, known, "requirement",
                          shift_id=require_identifier, competency_id=require_identifier)
    require_int_range(requirement.required_count, "required_count", minimum=1, maximum=50)
    return requirement


def _validate_availability(roster: Roster, item: StaffAvailability) -> StaffAvailability:
    window = cleaned_record(item, roster_id=require_identifier, staff_id=require_identifier)
    if window.roster_id != roster.roster_id:
        reject("availability belongs to another roster", "roster_mismatch")
    _whole_minutes(window.starts_at, window.ends_at, f"availability for {window.staff_id}")
    return window


def _validate_assignment(
    roster: Roster, item: RosterAssignment, known: set[str],
) -> RosterAssignment:
    return _scoped(roster, item, known, "assignment",
                   assignment_id=require_identifier, shift_id=require_identifier,
                   staff_id=require_identifier, competency_id=require_identifier)


NIGHT_SHIFT_MINUTES = 60


@dataclass(frozen=True)
class Violation:
    """One named reason a roster cannot run as planned."""

    code: str
    message: str
    staff_id: str = ""
    shift_id: str = ""
    competency_id: str = ""


@dataclass(frozen=True)
class ShiftCoverage:
    shift_id: str
    required_count: int
    assigned_count: int
    filled_count: int
    coverage: Fraction


@dataclass(frozen=True)
class RequirementCoverage(ShiftCoverage):
    competency_id: str


@dataclass(frozen=True)
class StaffLoad:
    staff_id: str
    minutes: int
    shift_count: int
    night_shifts: int
    night_minutes: int


@dataclass(frozen=True)
class Fairness:
    """Exact spread of load across the roster's staff pool."""

    staff_count: int
    mean_minutes: Fraction
    variance_minutes: Fraction
    min_minutes: int
    max_minutes: int
    range_minutes: int
    mean_night_shifts: Fraction
    variance_night_shifts: Fraction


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


def _night_overlap(shift: RosterShift) -> tuple[int, date | None]:
    """Minutes inside 23:00-06:00 UTC and the date that night began."""
    best_minutes, best_night = 0, None
    day = shift.starts_at.date() - timedelta(days=1)
    while day <= shift.ends_at.date():
        window_start = datetime.combine(day, time(23, 0), tzinfo=timezone.utc)
        window_end = datetime.combine(day + timedelta(days=1), time(6, 0),
                                      tzinfo=timezone.utc)
        overlap = min(shift.ends_at, window_end) - max(shift.starts_at, window_start)
        minutes = max(0, int(overlap.total_seconds()) // 60)
        if minutes > best_minutes:
            best_minutes, best_night = minutes, day
        day += timedelta(days=1)
    return best_minutes, best_night


def night_minutes(shift: RosterShift) -> int:
    return _night_overlap(shift)[0]


def is_night_shift(shift: RosterShift) -> bool:
    return night_minutes(shift) >= NIGHT_SHIFT_MINUTES


def night_date(shift: RosterShift) -> date | None:
    """Date the main night began; early-morning work belongs to it."""
    minutes, began = _night_overlap(shift)
    return began if minutes >= NIGHT_SHIFT_MINUTES else None


def _shift_map(bundle: RosterBundle) -> dict[str, RosterShift]:
    return {shift.shift_id: shift for shift in bundle.shifts}


def _distinct_slots(bundle: RosterBundle) -> set[tuple[str, str, str]]:
    """(shift, staff, competency) once each; repeats fill nothing."""
    return {(item.shift_id, item.staff_id, item.competency_id)
            for item in bundle.assignments}


def _staff_shifts(bundle: RosterBundle) -> dict[str, tuple[RosterShift, ...]]:
    """Distinct shifts per person, in time order, whatever the skill."""
    shifts = _shift_map(bundle)
    claimed: dict[str, set[str]] = {}
    for shift_id, staff_id, _ in _distinct_slots(bundle):
        claimed.setdefault(staff_id, set()).add(shift_id)
    return {staff_id: tuple(sorted((shifts[item] for item in ids),
                                    key=lambda shift: (shift.starts_at, shift.shift_id)))
            for staff_id, ids in claimed.items()}


def requirement_coverage(bundle: RosterBundle) -> tuple[RequirementCoverage, ...]:
    """Filled slots per requirement; duplicates and excess cap out."""
    slots = _distinct_slots(bundle)
    rows = []
    for item in bundle.requirements:
        assigned = len({staff for shift, staff, skill in slots
                        if shift == item.shift_id and skill == item.competency_id})
        filled = min(assigned, item.required_count)
        rows.append(RequirementCoverage(
            item.shift_id, item.required_count, assigned, filled,
            Fraction(filled, item.required_count), item.competency_id))
    return tuple(rows)


def shift_coverage(
    rows: tuple[RequirementCoverage, ...],
) -> tuple[ShiftCoverage, ...]:
    totals: dict[str, list[int]] = {}
    for coverage_row in rows:
        bucket = totals.setdefault(coverage_row.shift_id, [0, 0, 0])
        bucket[0] += coverage_row.required_count
        bucket[1] += coverage_row.assigned_count
        bucket[2] += coverage_row.filled_count
    return tuple(ShiftCoverage(shift_id, counts[0], counts[1], counts[2],
                                Fraction(counts[2], counts[0]))
                 for shift_id, counts in sorted(totals.items()))


def staff_loads(bundle: RosterBundle) -> tuple[StaffLoad, ...]:
    """Load per person in the pool: available or assigned, zeros kept.

    Keeping an available-but-unassigned person at zero is what makes
    the fairness variance honest; dropping them would flatter it.
    """
    pool = sorted({item.staff_id for item in bundle.availability}
                  | {item.staff_id for item in bundle.assignments})
    worked = _staff_shifts(bundle)
    loads = []
    for staff_id in pool:
        shifts = worked.get(staff_id, ())
        loads.append(StaffLoad(
            staff_id, sum(shift_minutes(shift) for shift in shifts), len(shifts),
            sum(is_night_shift(shift) for shift in shifts),
            sum(night_minutes(shift) for shift in shifts)))
    return tuple(loads)


def _mean_variance(values: list[int]) -> tuple[Fraction, Fraction]:
    if not values:
        return Fraction(0), Fraction(0)
    mean = Fraction(sum(values), len(values))
    variance = sum(((Fraction(value) - mean) ** 2 for value in values),
                   Fraction(0)) / len(values)
    return mean, variance


def fairness_of(loads: tuple[StaffLoad, ...]) -> Fairness:
    minutes = [load.minutes for load in loads]
    mean_minutes, variance_minutes = _mean_variance(minutes)
    mean_nights, variance_nights = _mean_variance(
        [load.night_shifts for load in loads])
    low, high = (min(minutes), max(minutes)) if minutes else (0, 0)
    return Fairness(len(loads), mean_minutes, variance_minutes, low, high,
                    high - low, mean_nights, variance_nights)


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
    for shift_id, staff_id, skill in sorted(_distinct_slots(bundle)):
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
    shifts = _shift_map(bundle)
    checked_pairs: set[tuple[str, str]] = set()
    for shift_id, staff_id, skill in sorted(_distinct_slots(bundle)):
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
    for staff_id, shifts in sorted(_staff_shifts(bundle).items()):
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
