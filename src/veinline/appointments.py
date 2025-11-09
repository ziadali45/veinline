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

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.donations import DonationType
from veinline.donors import Donor, EligibilityPolicy
from veinline.failures import reject
from veinline.retention import DistanceBand
from veinline.timeutil import require_all_aware, require_ordered
from veinline.validation import (
    ParseableEnum,
    ensure_transition,
    require_identifier,
    require_int_range,
    require_text,
)

MAX_CHAIRS = 60
MAX_NURSES = 60
MAX_SCREENERS = 30
MAX_MEDICAL_OFFICERS = 20
CHAIRS_PER_MEDICAL_OFFICER = 8
BASELINE_CHAIR_MINUTES = 45
MIN_WINDOW_MINUTES = 30
MAX_WINDOW_MINUTES = 960
MAX_OVERBOOK_PERCENT = 50


@dataclass(frozen=True)
class KindPolicy:
    """Resource minutes and booking interval for one donation kind."""

    chair_minutes: int
    nurse_minutes: int
    screener_minutes: int
    interval_days: int


KIND_POLICIES: dict[DonationType, KindPolicy] = {
    DonationType.WHOLE_BLOOD: KindPolicy(45, 20, 10, 84),
    DonationType.DOUBLE_RED_CELLS: KindPolicy(60, 25, 10, 84),
    DonationType.PLATELET_APHERESIS: KindPolicy(90, 30, 10, 14),
    # Plasma spacing is a booking rule (28 days between plasma
    # appointments), distinct from the collection interval table.
    DonationType.PLASMA_APHERESIS: KindPolicy(60, 25, 10, 28),
}


def kind_policy(kind: DonationType) -> KindPolicy:
    return KIND_POLICIES[kind]


def place_weight(kind: DonationType) -> Fraction:
    """Baseline places one appointment consumes, as an exact fraction."""
    return Fraction(kind_policy(kind).chair_minutes, BASELINE_CHAIR_MINUTES)


@dataclass(frozen=True)
class SessionPlan:
    """One planned appointment session, mirroring its stored row."""

    plan_id: str
    site_name: str
    session_date: date
    starts_at: datetime
    ends_at: datetime
    chairs: int
    nurses: int
    screeners: int
    medical_officers: int
    slot_minutes: int
    overbook_percent: int
    actor: str
    notes: str = ""

    @property
    def window_minutes(self) -> int:
        return int((self.ends_at - self.starts_at).total_seconds()) // 60

    @property
    def effective_chairs(self) -> int:
        """Chairs a medical officer can supervise, capped by chairs."""
        return min(self.chairs, self.medical_officers * CHAIRS_PER_MEDICAL_OFFICER)


def validate_session_plan(plan: SessionPlan) -> SessionPlan:
    """Normalise a plan, refusing staffing that cannot run a session."""
    plan_id = require_identifier(plan.plan_id, "plan_id")
    site_name = require_text(plan.site_name, "site_name")
    actor = require_text(plan.actor, "actor")
    require_int_range(plan.chairs, "chairs", minimum=1, maximum=MAX_CHAIRS)
    require_int_range(plan.nurses, "nurses", minimum=1, maximum=MAX_NURSES)
    require_int_range(plan.screeners, "screeners", minimum=1, maximum=MAX_SCREENERS)
    require_int_range(plan.medical_officers, "medical_officers",
                      minimum=1, maximum=MAX_MEDICAL_OFFICERS)
    require_int_range(plan.slot_minutes, "slot_minutes", minimum=5, maximum=60)
    require_int_range(plan.overbook_percent, "overbook_percent",
                      minimum=0, maximum=MAX_OVERBOOK_PERCENT)
    require_all_aware(plan.starts_at, plan.ends_at,
                      message="session plan times must carry a timezone")
    require_ordered(plan.starts_at, plan.ends_at,
                    start_field="starts_at", end_field="ends_at")
    if plan.starts_at.second or plan.ends_at.second or plan.starts_at.microsecond \
            or plan.ends_at.microsecond:
        reject("session plan times must be whole minutes", "plan_time_not_whole_minute")
    if plan.session_date != plan.starts_at.date():
        reject(f"session_date {plan.session_date} != starts_at date "
               f"{plan.starts_at.date()}", "session_date_mismatch")
    require_int_range(plan.window_minutes, "window_minutes",
                      minimum=MIN_WINDOW_MINUTES, maximum=MAX_WINDOW_MINUTES)
    if plan.slot_minutes > plan.window_minutes:
        reject("slot length exceeds the session window", "slot_exceeds_window")
    if plan.screeners * plan.slot_minutes < kind_policy(DonationType.WHOLE_BLOOD).screener_minutes:
        reject("screeners cannot clear one donor per slot", "screening_throughput_zero")
    return replace(plan, plan_id=plan_id, site_name=site_name, actor=actor,
                   notes=plan.notes.strip())


@dataclass(frozen=True)
class CapacityBreakdown:
    """Exact places per resource for one kind in one session window."""

    kind: DonationType
    window_minutes: int
    effective_chairs: int
    chair_places: int
    nurse_places: int
    screener_places: int
    capacity: int
    binding_resource: str


def session_capacity(plan: SessionPlan, kind: DonationType) -> CapacityBreakdown:
    """Places the window supports for ``kind``; the minimum binds.

    Ties name the earlier resource in chair, nurse, screener order,
    so the reported bottleneck is stable for a given roster.
    """
    policy = kind_policy(kind)
    window = plan.window_minutes
    chair_places = plan.effective_chairs * window // policy.chair_minutes
    nurse_places = plan.nurses * window // policy.nurse_minutes
    screener_places = plan.screeners * window // policy.screener_minutes
    places = (("chairs", chair_places), ("nurses", nurse_places),
              ("screeners", screener_places))
    binding, capacity = min(places, key=lambda item: item[1])
    return CapacityBreakdown(kind=kind, window_minutes=window,
                             effective_chairs=plan.effective_chairs,
                             chair_places=chair_places, nurse_places=nurse_places,
                             screener_places=screener_places, capacity=capacity,
                             binding_resource=binding)


def capacity_places(plan: SessionPlan) -> int:
    """Baseline (whole-blood) places bookings are weighted against."""
    return session_capacity(plan, DonationType.WHOLE_BLOOD).capacity


def overbook_places(plan: SessionPlan) -> int:
    """Extra places the overbooking policy allows, floored exactly."""
    return capacity_places(plan) * plan.overbook_percent // 100


def booking_limit_places(plan: SessionPlan) -> int:
    """Weighted places that may be confirmed, overbooking included."""
    return capacity_places(plan) + overbook_places(plan)


def slot_starts(plan: SessionPlan) -> tuple[datetime, ...]:
    """Appointment start grid: every ``slot_minutes`` inside the window."""
    starts: list[datetime] = []
    moment = plan.starts_at
    while moment < plan.ends_at:
        starts.append(moment)
        moment += timedelta(minutes=plan.slot_minutes)
    return tuple(starts)


def slot_capacity(plan: SessionPlan) -> int:
    """Starts allowed per slot: chairs, and screeners clearing intake."""
    screening = plan.screeners * plan.slot_minutes // 10
    return min(plan.effective_chairs, screening)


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
    WAITLISTED = "waitlisted"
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
    plan_id: str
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
    notes: str = ""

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
    earliest_on: date | None = None
    if last_relevant_on is not None:
        earliest_on = last_relevant_on + timedelta(days=kind_policy(kind).interval_days)
        if on < earliest_on:
            reasons.append("interval_not_met")
            reassess.append(earliest_on)
    if kind is DonationType.PLATELET_APHERESIS and \
            platelet_donations_last_year >= limits.max_platelet_donations_per_year:
        reasons.append("platelet_annual_limit_reached")
    return BookingEligibility(
        eligible=not reasons, reason_codes=tuple(reasons),
        reassess_on=max(reassess) if reassess and not donor.permanently_deferred else None,
        earliest_on=earliest_on)


NO_SHOW_MODERATE_SCORE, NO_SHOW_HIGH_SCORE, NO_SHOW_CRITICAL_SCORE = 25, 50, 75
EARLY_START_HOUR, LATE_START_HOUR = 8, 17


class NoShowBand(ParseableEnum):
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"

    @classmethod
    def for_score(cls, score: int) -> NoShowBand:
        require_int_range(score, "no_show_score", minimum=0, maximum=100)
        if score >= NO_SHOW_CRITICAL_SCORE:
            return cls.CRITICAL
        if score >= NO_SHOW_HIGH_SCORE:
            return cls.HIGH
        return cls.MODERATE if score >= NO_SHOW_MODERATE_SCORE else cls.LOW


@dataclass(frozen=True)
class NoShowFactors:
    """Inputs to the published no-show score; nothing is inferred."""

    prior_no_shows: int
    prior_attended: int
    first_time: bool
    lead_days: int
    distance_band: DistanceBand
    reminder_channel: ReminderChannel
    starts_at: datetime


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


def assess_no_show(factors: NoShowFactors) -> NoShowAssessment:
    """Exact integer score 0-100; every point is named in the result.

    History dominates: up to 40 points from the donor's own no-show
    rate (floored), then first-time status, booking lead, distance,
    reminder channel, and start timing on a 10-point base.
    """
    require_int_range(factors.prior_no_shows, "prior_no_shows", minimum=0, maximum=10_000)
    require_int_range(factors.prior_attended, "prior_attended", minimum=0, maximum=10_000)
    require_int_range(factors.lead_days, "lead_days", minimum=0, maximum=366)
    history_total = factors.prior_no_shows + factors.prior_attended
    history = 40 * factors.prior_no_shows // history_total if history_total else 0
    points = (("base", 10), ("prior_no_show_rate", history),
              ("first_time", 15 if factors.first_time else 0),
              ("lead_days", _lead_points(factors.lead_days)),
              ("distance", _DISTANCE_POINTS[factors.distance_band]),
              ("reminder_channel", factors.reminder_channel.no_show_points),
              ("weekend", 5 if factors.starts_at.weekday() in (5, 6) else 0),
              ("start_hour", _start_hour_points(factors.starts_at)))
    score = min(100, sum(value for _, value in points))
    return NoShowAssessment(score=score, band=NoShowBand.for_score(score),
                            factor_points=points)
