"""Booking decisions: concurrency, remaining places, expected
attendance, waitlist order, and confirm/waitlist/refuse verdicts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.appointments_booking import Appointment, AppointmentStatus, BookingEligibility
from veinline.appointments_capacity import (
    SessionPlan,
    booking_limit_places,
    kind_policy,
    slot_capacity,
)
from veinline.validation import ParseableEnum


def _peak_overlap(intervals: tuple[tuple[datetime, datetime], ...],
                  start: datetime, end: datetime) -> int:
    """Most intervals covering any instant of ``[start, end)``."""
    probes = [start, *(begin for begin, _ in intervals if start < begin < end)]
    return max((sum(1 for begin, finish in intervals if begin <= probe < finish)
                for probe in probes), default=0)


@dataclass(frozen=True)
class ConcurrencyState:
    chair_peak: int
    nurse_peak: int
    slot_starts: int
    reason_codes: tuple[str, ...]

    @property
    def fits(self) -> bool:
        return not self.reason_codes


def check_concurrency(plan: SessionPlan, booked: tuple[Appointment, ...],
                      candidate: Appointment) -> ConcurrencyState:
    """Whether one more booking fits chairs, nurses, and slot starts.

    Chair occupancy runs start to chair-free time, nurse occupancy
    for the kind's nurse minutes from the start, and starts in one
    slot are capped by screening throughput (``slot_capacity``).
    """
    confirmed = tuple(item for item in booked if item.status is AppointmentStatus.BOOKED)
    chair_peak = _peak_overlap(tuple((item.starts_at, item.ends_at) for item in confirmed),
                               candidate.starts_at, candidate.ends_at)
    nurse_end = candidate.starts_at + timedelta(
        minutes=kind_policy(candidate.kind).nurse_minutes)
    nurse_intervals = tuple(
        (item.starts_at,
         item.starts_at + timedelta(minutes=kind_policy(item.kind).nurse_minutes))
        for item in confirmed)
    nurse_peak = _peak_overlap(nurse_intervals, candidate.starts_at, nurse_end)
    same_slot = sum(1 for item in confirmed if item.starts_at == candidate.starts_at)
    clashes: list[str] = []
    if chair_peak >= plan.effective_chairs:
        clashes.append("chair_capacity_full_at_slot")
    if nurse_peak >= plan.nurses:
        clashes.append("nurse_capacity_full_at_slot")
    if same_slot >= slot_capacity(plan):
        clashes.append("slot_start_capacity_full")
    return ConcurrencyState(chair_peak, nurse_peak, same_slot, tuple(clashes))


def confirmed_weight(booked: tuple[Appointment, ...]) -> Fraction:
    """Weighted baseline places confirmed bookings already consume."""
    return sum((item.weight for item in booked
                if item.status is AppointmentStatus.BOOKED), Fraction(0))


def remaining_places(plan: SessionPlan, booked: tuple[Appointment, ...]) -> Fraction:
    """Exact places left under the booking limit, overbooking included."""
    return Fraction(booking_limit_places(plan)) - confirmed_weight(booked)


def expected_attendance(booked: tuple[Appointment, ...]) -> Fraction:
    """Exact expected attendees: sum of (100 - score) / 100, confirmed."""
    return sum((Fraction(100 - item.no_show_score, 100) for item in booked
                if item.status is AppointmentStatus.BOOKED), Fraction(0))


def expected_no_shows(booked: tuple[Appointment, ...]) -> Fraction:
    confirmed = sum(1 for item in booked if item.status is AppointmentStatus.BOOKED)
    return Fraction(confirmed) - expected_attendance(booked)


def waitlist_order(appointments: tuple[Appointment, ...]) -> tuple[Appointment, ...]:
    """Promotion order: earliest request, then lowest no-show score."""
    waiting = [item for item in appointments
               if item.status is AppointmentStatus.WAITLISTED]
    return tuple(sorted(waiting, key=lambda item: (item.booked_at, item.no_show_score,
                                                   item.appointment_id)))


def waitlist_position(appointments: tuple[Appointment, ...],
                      appointment_id: str) -> int | None:
    """1-based waitlist position, or None when not waitlisted."""
    for position, item in enumerate(waitlist_order(appointments), start=1):
        if item.appointment_id == appointment_id:
            return position
    return None


class BookingOutcomeKind(ParseableEnum):
    CONFIRMED = "confirmed"
    WAITLISTED = "waitlisted"
    REFUSED = "refused"


@dataclass(frozen=True)
class BookingDecision:
    outcome: BookingOutcomeKind
    reason_codes: tuple[str, ...]
    remaining_before: Fraction
    concurrency: ConcurrencyState


def decide_booking(plan: SessionPlan, booked: tuple[Appointment, ...],
                   candidate: Appointment, eligibility: BookingEligibility,
                   *, allow_waitlist: bool) -> BookingDecision:
    """Confirm, waitlist, or refuse one candidate, with every reason.

    Ineligibility always refuses (a waitlist place cannot cure an
    interval that has not run by the session date). Capacity reasons
    -- weighted places exhausted under the overbooking limit, or a
    chair/nurse/slot-start clash -- waitlist when the donor asked
    for that, and refuse otherwise.
    """
    remaining = remaining_places(plan, booked)
    concurrency = check_concurrency(plan, booked, candidate)
    if not eligibility.eligible:
        return BookingDecision(BookingOutcomeKind.REFUSED, eligibility.reason_codes,
                               remaining, concurrency)
    reasons = list(concurrency.reason_codes)
    if candidate.weight > remaining:
        reasons.append("session_full")
    if not reasons:
        return BookingDecision(BookingOutcomeKind.CONFIRMED, (), remaining, concurrency)
    outcome = BookingOutcomeKind.WAITLISTED if allow_waitlist else BookingOutcomeKind.REFUSED
    return BookingDecision(outcome, tuple(reasons), remaining, concurrency)
