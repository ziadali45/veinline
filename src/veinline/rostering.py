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

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from veinline.failures import reject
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
class Roster:
    """One recorded planning period and the rules it is judged by."""

    roster_id: str
    name: str
    starts_on: date
    ends_on: date
    rules: WorkingTimeRules
    actor: str
    created_at: datetime
    notes: str = ""


@dataclass(frozen=True)
class RosterShift:
    roster_id: str
    shift_id: str
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class ShiftRequirement:
    """How many holders of one competency one shift needs."""

    roster_id: str
    shift_id: str
    competency_id: str
    required_count: int


@dataclass(frozen=True)
class StaffAvailability:
    """One window a staff member declared themselves available in."""

    roster_id: str
    staff_id: str
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class RosterAssignment:
    """One planner decision: this person fills this skill slot."""

    assignment_id: str
    roster_id: str
    shift_id: str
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
    roster = cleaned_record(bundle.roster, roster_id=require_identifier, name=require_text,
                            actor=require_text, rules=validate_rules(bundle.roster.rules))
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
    cleaned = cleaned_record(shift, roster_id=require_identifier, shift_id=require_identifier)
    if cleaned.roster_id != roster.roster_id:
        reject(f"shift {cleaned.shift_id} belongs to another roster", "roster_mismatch")
    minutes = shift_minutes(cleaned)
    if minutes > MAX_SHIFT_MINUTES:
        reject(f"shift {cleaned.shift_id} runs {minutes} minutes; a shift is at most a day",
               "shift_too_long_input")
    if not roster.starts_on <= cleaned.starts_at.date() <= roster.ends_on:
        reject(f"shift {cleaned.shift_id} starts outside the roster period",
               "shift_outside_roster")
    if cleaned.ends_at.date() > roster.ends_on + timedelta(days=1):
        reject(f"shift {cleaned.shift_id} ends after the roster period", "shift_outside_roster")
    return cleaned


def _validate_requirement(
    roster: Roster, item: ShiftRequirement, known: set[str],
) -> ShiftRequirement:
    cleaned = cleaned_record(item, roster_id=require_identifier, shift_id=require_identifier,
                             competency_id=require_identifier)
    if cleaned.roster_id != roster.roster_id or cleaned.shift_id not in known:
        reject(f"requirement names unknown shift {cleaned.shift_id}", "unknown_shift")
    require_int_range(cleaned.required_count, "required_count", minimum=1, maximum=50)
    return cleaned


def _validate_availability(roster: Roster, item: StaffAvailability) -> StaffAvailability:
    cleaned = cleaned_record(item, roster_id=require_identifier, staff_id=require_identifier)
    if cleaned.roster_id != roster.roster_id:
        reject("availability belongs to another roster", "roster_mismatch")
    _whole_minutes(cleaned.starts_at, cleaned.ends_at, f"availability for {cleaned.staff_id}")
    return cleaned


def _validate_assignment(
    roster: Roster, item: RosterAssignment, known: set[str],
) -> RosterAssignment:
    cleaned = cleaned_record(
        item, assignment_id=require_identifier, roster_id=require_identifier,
        shift_id=require_identifier, staff_id=require_identifier,
        competency_id=require_identifier)
    if cleaned.roster_id != roster.roster_id or cleaned.shift_id not in known:
        reject(f"assignment names unknown shift {cleaned.shift_id}", "unknown_shift")
    return cleaned


