"""Donor appointments and collection-session planning.

A session plan states the chairs and staff rostered for one site
window; capacity is exact integer arithmetic over that window, never
an estimate typed in by hand. Each donation kind occupies a chair, a
nurse, and a screener for a published number of minutes, so the
binding resource (chairs, nurses, or screeners) is whichever runs out
first. Bookings consume exact fractional places against the
whole-blood baseline, which lets a platelet appointment (twice the
chair time) and a plasma appointment (four thirds) share one limit.
Overbooking is a stated percentage of baseline places, floored, so
the number of extra places is reproducible by hand.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.appointments_booking import (
    APPOINTMENT_TRANSITIONS,
    Appointment,
    AppointmentStatus,
    BookingEligibility,
    ReminderChannel,
    check_booking_eligibility,
    ensure_appointment_transition,
    lead_days_between,
    validate_appointment,
)
from veinline.appointments_capacity import (
    BASELINE_CHAIR_MINUTES,
    CHAIRS_PER_MEDICAL_OFFICER,
    KIND_POLICIES,
    MAX_CHAIRS,
    MAX_MEDICAL_OFFICERS,
    MAX_NURSES,
    MAX_OVERBOOK_PERCENT,
    MAX_SCREENERS,
    MAX_WINDOW_MINUTES,
    MIN_WINDOW_MINUTES,
    CapacityBreakdown,
    KindPolicy,
    SessionPlan,
    booking_limit_places,
    capacity_places,
    kind_policy,
    overbook_places,
    place_weight,
    session_capacity,
    slot_capacity,
    slot_starts,
    validate_session_plan,
)
from veinline.appointments_risk import (
    EARLY_START_HOUR,
    LATE_START_HOUR,
    NO_SHOW_CRITICAL_SCORE,
    NO_SHOW_HIGH_SCORE,
    NO_SHOW_MODERATE_SCORE,
    NoShowAssessment,
    NoShowBand,
    ReminderKind,
    ReminderSlot,
    assess_no_show,
    reminder_schedule,
)
from veinline.validation import ParseableEnum

__all__ = [
    "APPOINTMENT_TRANSITIONS", "BASELINE_CHAIR_MINUTES", "CHAIRS_PER_MEDICAL_OFFICER",
    "EARLY_START_HOUR", "KIND_POLICIES", "LATE_START_HOUR", "MAX_CHAIRS",
    "MAX_MEDICAL_OFFICERS", "MAX_NURSES", "MAX_OVERBOOK_PERCENT", "MAX_SCREENERS",
    "MAX_WINDOW_MINUTES", "MIN_WINDOW_MINUTES", "NO_SHOW_CRITICAL_SCORE",
    "NO_SHOW_HIGH_SCORE", "NO_SHOW_MODERATE_SCORE", "Appointment", "AppointmentStatus",
    "BookingDecision", "BookingEligibility", "BookingOutcomeKind", "CapacityBreakdown",
    "ConcurrencyState", "KindPolicy", "NoShowAssessment", "NoShowBand", "ReminderChannel",
    "ReminderKind", "ReminderSlot", "SessionPlan", "assess_no_show", "booking_limit_places",
    "capacity_places", "check_booking_eligibility", "check_concurrency", "confirmed_weight",
    "decide_booking", "ensure_appointment_transition", "expected_attendance",
    "expected_no_shows", "kind_policy", "lead_days_between", "overbook_places",
    "place_weight", "remaining_places", "reminder_schedule", "session_capacity",
    "slot_capacity", "slot_starts", "validate_appointment", "validate_session_plan",
    "waitlist_order", "waitlist_position",
]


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
