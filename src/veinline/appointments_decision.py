"""Booking decisions: concurrency, remaining places, expected
attendance, waitlist order, and confirm/waitlist/refuse verdicts.

Ineligibility always refuses: a waitlist place cannot cure an
interval that has not run by the session date. Capacity reasons --
weighted places exhausted under the overbooking limit, or a chair,
nurse, or slot-start clash -- waitlist when the donor asked for
that and refuse otherwise. Expected attendance is exact fractions
of confirmed bookings, never a rounded headcount."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline import appointments_capacity as capacity
from veinline.appointments_booking import Appointment, AppointmentStatus, BookingEligibility
from veinline.records import Reasoned
from veinline.validation import ParseableEnum


def _peak_overlap(intervals: tuple[tuple[datetime, datetime], ...],
                  start: datetime, end: datetime) -> int:
    """Most intervals covering any instant of ``[start, end)``."""
    probes = [start, *(begin for begin, _ in intervals if start < begin < end)]
    return max((sum(1 for begin, finish in intervals if begin <= probe < finish)
                for probe in probes), default=0)


def _confirmed(booked: tuple[Appointment, ...]) -> tuple[Appointment, ...]:
    """Bookings holding a confirmed place, in the order given."""
    return tuple(item for item in booked if item.status is AppointmentStatus.BOOKED)


def _nurse_interval(item: Appointment) -> tuple[datetime, datetime]:
    """When a nurse is occupied by one booking, start to nurse-free."""
    return (item.starts_at,
            item.starts_at + timedelta(minutes=capacity.kind_policy(item.kind).nurse_minutes))


@dataclass(frozen=True)
class ConcurrencyState(Reasoned):
    chair_peak: int
    nurse_peak: int
    slot_starts: int

    @property
    def fits(self) -> bool:
        return not self.reason_codes


def check_concurrency(plan: capacity.SessionPlan, booked: tuple[Appointment, ...],
                      candidate: Appointment) -> ConcurrencyState:
    """Whether one more booking fits chairs, nurses, and slot starts.

    Chair occupancy runs start to chair-free time, nurse occupancy
    for the kind's nurse minutes from the start, and starts in one
    slot are capped by screening throughput (``slot_capacity``).
    """
    confirmed = _confirmed(booked)
    chair_peak = _peak_overlap(tuple((item.starts_at, item.ends_at) for item in confirmed),
                               candidate.starts_at, candidate.ends_at)
    nurse_peak = _peak_overlap(tuple(_nurse_interval(item) for item in confirmed),
                               candidate.starts_at, _nurse_interval(candidate)[1])
    same_slot = sum(1 for item in confirmed if item.starts_at == candidate.starts_at)
    clashes = tuple(code for peak, limit, code in (
        (chair_peak, plan.effective_chairs, "chair_capacity_full_at_slot"),
        (nurse_peak, plan.nurses, "nurse_capacity_full_at_slot"),
        (same_slot, capacity.slot_capacity(plan), "slot_start_capacity_full")) if peak >= limit)
    return ConcurrencyState(chair_peak, nurse_peak, same_slot, reason_codes=clashes)


def confirmed_weight(booked: tuple[Appointment, ...]) -> Fraction:
    """Weighted baseline places confirmed bookings already consume."""
    return sum((item.weight for item in _confirmed(booked)), Fraction(0))


def remaining_places(plan: capacity.SessionPlan, booked: tuple[Appointment, ...]) -> Fraction:
    """Exact places left under the booking limit, overbooking included."""
    return Fraction(capacity.booking_limit_places(plan)) - confirmed_weight(booked)


def expected_attendance(booked: tuple[Appointment, ...]) -> Fraction:
    """Exact expected attendees: sum of (100 - score) / 100, confirmed."""
    return sum((Fraction(100 - item.no_show_score, 100)
                for item in _confirmed(booked)), Fraction(0))


def expected_no_shows(booked: tuple[Appointment, ...]) -> Fraction:
    return Fraction(len(_confirmed(booked))) - expected_attendance(booked)


def waitlist_order(appointments: tuple[Appointment, ...]) -> tuple[Appointment, ...]:
    """Promotion order: earliest request, then lowest no-show score."""
    waiting = [item for item in appointments
               if item.status is AppointmentStatus.WAITLISTED]
    return tuple(sorted(waiting, key=lambda item: (item.booked_at, item.no_show_score,
                                                   item.appointment_id)))


def waitlist_position(appointments: tuple[Appointment, ...],
                      appointment_id: str) -> int | None:
    """1-based waitlist position, or None when not waitlisted."""
    return next((position for position, item in enumerate(waitlist_order(appointments), 1)
                 if item.appointment_id == appointment_id), None)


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


def decide_booking(plan: capacity.SessionPlan, booked: tuple[Appointment, ...],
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

    def decision(outcome: BookingOutcomeKind, reasons: tuple[str, ...]) -> BookingDecision:
        return BookingDecision(outcome, reasons, remaining, concurrency)

    if not eligibility.eligible:
        return decision(BookingOutcomeKind.REFUSED, eligibility.reason_codes)
    reasons = list(concurrency.reason_codes)
    if candidate.weight > remaining:
        reasons.append("session_full")
    if not reasons:
        return decision(BookingOutcomeKind.CONFIRMED, ())
    outcome = BookingOutcomeKind.WAITLISTED if allow_waitlist else BookingOutcomeKind.REFUSED
    return decision(outcome, tuple(reasons))
