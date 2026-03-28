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

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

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
from veinline.donations import DonationType
from veinline.donors import Donor, EligibilityPolicy
from veinline.failures import reject
from veinline.retention import DistanceBand
from veinline.timeutil import require_all_aware
from veinline.validation import (
    ParseableEnum,
    ensure_transition,
    require_identifier,
    require_int_range,
    require_text,
)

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

class ReminderChannel(ParseableEnum):
    """How the donor asked to be reminded; ``none`` means no reminders."""

    NONE = "none"
    EMAIL = "email"
    SMS = "sms"
    PHONE = "phone"
    POST = "post"

    @property
    def no_show_points(self) -> int:
        return {ReminderChannel.NONE: 8, ReminderChannel.POST: 5,
                ReminderChannel.PHONE: 2, ReminderChannel.SMS: 0,
                ReminderChannel.EMAIL: 0}[self]


class AppointmentStatus(ParseableEnum):
    BOOKED = "booked"
    WAITLISTED = "waitlisted"  # in the promotion queue
    CANCELLED = "cancelled"
    ATTENDED = "attended"
    NO_SHOW = "no_show"

    @property
    def is_active(self) -> bool:
        return self in (AppointmentStatus.BOOKED, AppointmentStatus.WAITLISTED)


# A waitlisted donor is promoted, cancels, or is closed as a no-show
# when the session passes; only a confirmed booking can be attended.
APPOINTMENT_TRANSITIONS: dict[AppointmentStatus, frozenset[AppointmentStatus]] = {
    AppointmentStatus.BOOKED: frozenset({AppointmentStatus.CANCELLED,
        AppointmentStatus.ATTENDED, AppointmentStatus.NO_SHOW}),
    AppointmentStatus.WAITLISTED: frozenset({AppointmentStatus.BOOKED,
        AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW}),
    AppointmentStatus.CANCELLED: frozenset(),
    AppointmentStatus.ATTENDED: frozenset(),
    AppointmentStatus.NO_SHOW: frozenset(),
}


def ensure_appointment_transition(current: AppointmentStatus,
                                  target: AppointmentStatus) -> None:
    ensure_transition(current, target, APPOINTMENT_TRANSITIONS, entity="appointment")


def lead_days_between(booked_at: datetime, starts_at: datetime) -> int:
    """Whole calendar days between booking and appointment dates."""
    return (starts_at.date() - booked_at.date()).days


@dataclass(frozen=True)
class Appointment:
    """One donor booking, mirroring ``donor_appointments`` columns.

    The no-show factor snapshot (prior counts, lead days, distance,
    channel, score) is stored with the booking so the score that
    justified any overbooking decision stays auditable afterwards.
    """

    appointment_id: str
    plan_id: str  # session plan booked into
    donor_id: str
    kind: DonationType
    starts_at: datetime
    booked_at: datetime
    status: AppointmentStatus
    distance_band: DistanceBand
    reminder_channel: ReminderChannel
    lead_days: int
    prior_no_shows: int
    prior_attended: int
    first_time: bool
    no_show_score: int
    actor: str
    notes: str = field(default="")  # free-text booking note

    @property
    def ends_at(self) -> datetime:
        """When the chair is freed: start plus the kind's chair time."""
        return self.starts_at + timedelta(minutes=kind_policy(self.kind).chair_minutes)

    @property
    def weight(self) -> Fraction:
        return place_weight(self.kind)


def validate_appointment(appointment: Appointment) -> Appointment:
    """Normalise a booking, refusing an inconsistent factor snapshot."""
    appointment_id = require_identifier(appointment.appointment_id, "appointment_id")
    plan_id = require_identifier(appointment.plan_id, "plan_id")
    donor_id = require_identifier(appointment.donor_id, "donor_id")
    actor = require_text(appointment.actor, "actor")
    require_all_aware(appointment.starts_at, appointment.booked_at,
                      message="appointment times must carry a timezone")
    if appointment.booked_at > appointment.starts_at:
        reject("booking time is after the appointment start", "booked_after_start")
    if appointment.lead_days != lead_days_between(appointment.booked_at, appointment.starts_at):
        reject("lead_days does not match booked_at and starts_at", "lead_days_mismatch")
    require_int_range(appointment.prior_no_shows, "prior_no_shows", minimum=0, maximum=10_000)
    require_int_range(appointment.prior_attended, "prior_attended", minimum=0, maximum=10_000)
    require_int_range(appointment.no_show_score, "no_show_score", minimum=0, maximum=100)
    return replace(appointment, appointment_id=appointment_id, plan_id=plan_id,
                   donor_id=donor_id, actor=actor, notes=appointment.notes.strip())


@dataclass(frozen=True)
class BookingEligibility:
    """Whether a donor may book ``kind`` on a date, with every reason."""

    eligible: bool
    reason_codes: tuple[str, ...] = ()
    reassess_on: date | None = None
    earliest_on: date | None = None


def check_booking_eligibility(
        donor: Donor, kind: DonationType, *, on: date,
        last_relevant_on: date | None, platelet_donations_last_year: int = 0,
        policy: EligibilityPolicy | None = None) -> BookingEligibility:
    """Interval/deferral/age/weight check for booking, not collection.

    Haemoglobin is measured at the session, so it is deliberately not
    a booking reason; everything time alone can cure carries the
    earliest date the donor could book for.
    """
    limits = policy or EligibilityPolicy()
    reasons: list[str] = []
    reassess: list[date] = []
    if donor.permanently_deferred:
        reasons.append("permanently_deferred")
    if donor.deferred_until is not None and on < donor.deferred_until:
        reasons.append("temporarily_deferred")
        reassess.append(donor.deferred_until)
    age = donor.age_on(on)
    if age < limits.min_age_years:
        reasons.append("under_minimum_age")
    elif age > limits.max_age_years:
        reasons.append("over_maximum_age")
    if donor.weight_kg is None:
        reasons.append("weight_not_recorded")
    elif donor.weight_kg < limits.min_weight_kg:
        reasons.append("under_minimum_weight")
    earliest: date | None = None
    if last_relevant_on is not None:
        earliest = last_relevant_on + timedelta(days=kind_policy(kind).interval_days)
        if on < earliest:
            reasons.append("interval_not_met")
            reassess.append(earliest)
    if kind is DonationType.PLATELET_APHERESIS and \
            platelet_donations_last_year >= limits.max_platelet_donations_per_year:
        reasons.append("platelet_annual_limit_reached")
    return BookingEligibility(
        eligible=not reasons, reason_codes=tuple(reasons),
        reassess_on=max(reassess) if reassess and not donor.permanently_deferred else None,
        earliest_on=earliest)


NO_SHOW_MODERATE_SCORE, NO_SHOW_HIGH_SCORE, NO_SHOW_CRITICAL_SCORE = 25, 50, 75
EARLY_START_HOUR, LATE_START_HOUR = 8, 17


def _require_no_show_score(score: int) -> int:
    return require_int_range(score, "no_show_score", minimum=0, maximum=100)


class NoShowBand(ParseableEnum):
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"

    @classmethod
    def for_score(cls, score: int) -> NoShowBand:
        _require_no_show_score(score)
        if score >= NO_SHOW_CRITICAL_SCORE:
            return cls.CRITICAL
        if score >= NO_SHOW_HIGH_SCORE:
            return cls.HIGH
        return cls.MODERATE if score >= NO_SHOW_MODERATE_SCORE else cls.LOW


@dataclass(frozen=True)
class NoShowAssessment:
    score: int
    band: NoShowBand
    factor_points: tuple[tuple[str, int], ...]


_DISTANCE_POINTS = {DistanceBand.NEAR: 0, DistanceBand.MODERATE: 5,
                    DistanceBand.FAR: 10, DistanceBand.UNKNOWN: 4}


_LEAD_POINTS = ((30, 12), (14, 8), (7, 4))


def _lead_points(lead_days: int) -> int:
    return next((points for days, points in _LEAD_POINTS if lead_days >= days), 0)


def _start_hour_points(starts_at: datetime) -> int:
    if starts_at.hour < EARLY_START_HOUR:
        return 6
    return 4 if starts_at.hour >= LATE_START_HOUR else 0


def assess_no_show(*, prior_no_shows: int, prior_attended: int, first_time: bool,
                   lead_days: int, distance_band: DistanceBand,
                   reminder_channel: ReminderChannel,
                   starts_at: datetime) -> NoShowAssessment:
    """Exact integer score 0-100; every point is named in the result.

    History dominates: up to 40 points from the donor's own no-show
    rate (floored), then first-time status, booking lead, distance,
    reminder channel, and start timing on a 10-point base.
    """
    require_int_range(prior_no_shows, "prior_no_shows", minimum=0, maximum=10_000)
    require_int_range(prior_attended, "prior_attended", minimum=0, maximum=10_000)
    require_int_range(lead_days, "lead_days", minimum=0, maximum=366)
    history_total = prior_no_shows + prior_attended
    history = 40 * prior_no_shows // history_total if history_total else 0
    points = (("base", 10), ("prior_no_show_rate", history),
              ("first_time", 15 if first_time else 0),
              ("lead_days", _lead_points(lead_days)),
              ("distance", _DISTANCE_POINTS[distance_band]),
              ("reminder_channel", reminder_channel.no_show_points),
              ("weekend", 5 if starts_at.weekday() in (5, 6) else 0),
              ("start_hour", _start_hour_points(starts_at)))
    score = min(100, sum(value for _, value in points))
    return NoShowAssessment(score=score, band=NoShowBand.for_score(score),
                            factor_points=points)


class ReminderKind(ParseableEnum):
    CONFIRMATION = "confirmation"
    WEEK_BEFORE = "week_before"
    TWO_DAYS_BEFORE = "two_days_before"
    DAY_BEFORE = "day_before"
    DAY_OF = "day_of"


@dataclass(frozen=True)
class ReminderSlot:
    kind: ReminderKind
    remind_at: datetime
    channel: ReminderChannel


def reminder_schedule(booked_at: datetime, starts_at: datetime,
                      channel: ReminderChannel, score: int) -> tuple[ReminderSlot, ...]:
    """Reminders for one booking, in time order.

    Confirmation goes at booking; then a week and two days before,
    an extra day-before reminder for high no-show scores (50+), and
    a day-of reminder three hours ahead. A reminder that would land
    at or before booking, or at/after the start, is dropped rather
    than sent late; channel ``none`` schedules nothing at all.
    """
    require_all_aware(booked_at, starts_at,
                      message="reminder times must carry a timezone")
    _require_no_show_score(score)
    if channel is ReminderChannel.NONE:
        return ()
    candidates = [(ReminderKind.CONFIRMATION, booked_at),
                  (ReminderKind.WEEK_BEFORE, starts_at - timedelta(days=7)),
                  (ReminderKind.TWO_DAYS_BEFORE, starts_at - timedelta(days=2))]
    if NoShowBand.for_score(score) in (NoShowBand.HIGH, NoShowBand.CRITICAL):
        candidates.append((ReminderKind.DAY_BEFORE, starts_at - timedelta(days=1)))
    candidates.append((ReminderKind.DAY_OF, starts_at - timedelta(hours=3)))
    return tuple(ReminderSlot(kind, moment, channel) for kind, moment in candidates
                 if kind is ReminderKind.CONFIRMATION or booked_at < moment < starts_at)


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
