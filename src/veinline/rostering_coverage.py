"""Roster coverage measurement: night work, filled slots, staff load,
and load fairness, all in exact minutes and ``Fraction`` shares.

Assignments collapse to distinct (shift, staff, competency) slots
before anything is counted, so a duplicated assignment fills no
extra place. The staff pool keeps available-but-unassigned people
at zero load, which is what makes the fairness variance honest.
A night shift holds at least sixty minutes inside 23:00-06:00 UTC,
attributed to the date that night began."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction

from veinline.rostering_model import RosterBundle, RosterShift, ShiftRequirement, shift_minutes
from veinline.timeutil import elapsed_minutes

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


def _night_overlap(shift: RosterShift) -> tuple[int, date | None]:
    """Minutes inside 23:00-06:00 UTC and the date that night began."""
    best_minutes, best_night = 0, None
    day = shift.starts_at.date() - timedelta(days=1)
    while day <= shift.ends_at.date():
        window_start = datetime.combine(day, time(23, 0), tzinfo=timezone.utc)
        window_end = window_start + timedelta(hours=7)  # 23:00 to 06:00 UTC
        minutes = max(0, elapsed_minutes(max(shift.starts_at, window_start),
                                         min(shift.ends_at, window_end)))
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


def shift_map(bundle: RosterBundle) -> dict[str, RosterShift]:
    return {shift.shift_id: shift for shift in bundle.shifts}


def distinct_slots(bundle: RosterBundle) -> set[tuple[str, str, str]]:
    """(shift, staff, competency) once each; repeats fill nothing."""
    return {(item.shift_id, item.staff_id, item.competency_id)
            for item in bundle.assignments}


def staff_shifts(bundle: RosterBundle) -> dict[str, tuple[RosterShift, ...]]:
    """Distinct shifts per person, in time order, whatever the skill."""
    shifts = shift_map(bundle)
    claimed: dict[str, set[str]] = {}
    for shift_id, staff_id, _ in distinct_slots(bundle):
        claimed.setdefault(staff_id, set()).add(shift_id)
    return {staff_id: tuple(sorted((shifts[item] for item in ids),
                                    key=lambda shift: (shift.starts_at, shift.shift_id)))
            for staff_id, ids in claimed.items()}


def requirement_coverage(bundle: RosterBundle) -> tuple[RequirementCoverage, ...]:
    """Filled slots per requirement; duplicates and excess cap out."""
    assigned_staff: dict[tuple[str, str], set[str]] = {}
    for shift_id, staff_id, skill in distinct_slots(bundle):
        assigned_staff.setdefault((shift_id, skill), set()).add(staff_id)

    def coverage_row(item: ShiftRequirement) -> RequirementCoverage:
        assigned = len(assigned_staff.get((item.shift_id, item.competency_id), ()))
        filled = min(assigned, item.required_count)
        return RequirementCoverage(
            item.shift_id, item.required_count, assigned, filled,
            Fraction(filled, item.required_count), item.competency_id)

    return tuple(coverage_row(item) for item in bundle.requirements)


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


def staff_pool(bundle: RosterBundle) -> tuple[str, ...]:
    """Every staff id the roster mentions: available or assigned."""
    return tuple(sorted({item.staff_id for item in bundle.availability}
                        | {item.staff_id for item in bundle.assignments}))


def competency_pool(bundle: RosterBundle) -> tuple[str, ...]:
    """Every competency id the roster mentions: required or assigned."""
    return tuple(sorted({item.competency_id for item in bundle.requirements}
                        | {item.competency_id for item in bundle.assignments}))


def staff_loads(bundle: RosterBundle) -> tuple[StaffLoad, ...]:
    """Load per person in the pool: available or assigned, zeros kept.

    Keeping an available-but-unassigned person at zero is what makes
    the fairness variance honest; dropping them would flatter it.
    """
    pool = staff_pool(bundle)
    worked = staff_shifts(bundle)
    loads = []
    for staff_id in pool:
        shifts = worked.get(staff_id, ())
        loads.append(StaffLoad(
            staff_id, sum(shift_minutes(shift) for shift in shifts), len(shifts),
            sum(is_night_shift(shift) for shift in shifts),
            sum(night_minutes(shift) for shift in shifts)))
    return tuple(loads)


def _mean_variance(values: list[int]) -> tuple[Fraction, Fraction]:
    """Exact population mean/variance; an empty pool reads as zero."""
    mean = Fraction(sum(values), len(values)) if values else Fraction(0)
    variance = (sum(((Fraction(value) - mean) ** 2 for value in values), Fraction(0))
                / len(values) if values else Fraction(0))
    return mean, variance


def fairness_of(loads: tuple[StaffLoad, ...]) -> Fairness:
    minutes = [load.minutes for load in loads]
    mean_minutes, variance_minutes = _mean_variance(minutes)
    mean_nights, variance_nights = _mean_variance(
        [load.night_shifts for load in loads])
    low, high = (min(minutes), max(minutes)) if minutes else (0, 0)
    return Fairness(len(loads), mean_minutes, variance_minutes, low, high,
                    high - low, mean_nights, variance_nights)
