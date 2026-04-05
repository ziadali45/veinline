"""Roster records and bundle validation: the planning period, shifts,
skill requirements, availability, and assignments. Validation refuses
only what cannot describe a roster; feasibility is judged separately.

A bundle is the unit of recording: every shift needs at least one
skill requirement, identifiers must not repeat inside the bundle,
and shift/availability windows are whole minutes inside the period.
Actor and creation time may be placeholders here; the store stamps
both from the audited mutation that records the roster."""

from __future__ import annotations

from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TypeVar

from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import elapsed_minutes, require_all_aware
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
    return elapsed_minutes(start, end)


def shift_minutes(shift: RosterShift) -> int:
    return _whole_minutes(shift.starts_at, shift.ends_at, f"shift {shift.shift_id}")


def _require_unique(values: Sequence[Hashable], message: str, code: str) -> None:
    """Refuse a repeated entry in one bundle section, naming the section."""
    if len(set(values)) != len(values):
        reject(message, code)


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
    _require_unique(shift_ids, "shift identifiers must not repeat within a roster",
                    "duplicate_shift")
    known = set(shift_ids)
    requirements = tuple(_validate_requirement(roster, item, known)
                         for item in bundle.requirements)
    _require_unique([(item.shift_id, item.competency_id) for item in requirements],
                    "one requirement per shift and competency", "duplicate_requirement")
    unrequired = known - {item.shift_id for item in requirements}
    if unrequired:
        reject(f"shift {sorted(unrequired)[0]} has no skill requirement",
               "shift_without_requirement")
    availability = tuple(_validate_availability(roster, item) for item in bundle.availability)
    _require_unique([(item.staff_id, item.starts_at, item.ends_at) for item in availability],
                    "an availability window must not repeat", "duplicate_availability")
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


ScopedT = TypeVar("ScopedT", bound=_ShiftScoped)


def _scoped(roster: Roster, item: ScopedT, known: set[str], noun: str,
            **cleaners: object) -> ScopedT:
    """Clean a shift-scoped row and refuse foreign or unknown shifts."""
    cleaned = cleaned_record(item, roster_id=require_identifier, **cleaners)
    if cleaned.roster_id != roster.roster_id or cleaned.shift_id not in known:
        reject(f"{noun} names unknown shift {cleaned.shift_id}", "unknown_shift")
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
