"""Donor bookings: appointment records, status transitions, and the
booking-time eligibility check (interval, deferral, age, weight).

The no-show factor snapshot stored with each booking keeps the
score that justified any overbooking decision auditable afterwards.
Eligibility here is for booking, not collection: haemoglobin is
measured at the session, so it is deliberately not a booking reason.
Only a confirmed booking can be attended; a waitlisted donor is
promoted, cancels, or is closed as a no-show when the session passes."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline import validation
from veinline.appointments_capacity import kind_policy, place_weight
from veinline.donations import DonationType
from veinline.donors import Donor, EligibilityPolicy
from veinline.failures import reject
from veinline.records import Noted
from veinline.retention import DistanceBand
from veinline.timeutil import require_all_aware


class ReminderChannel(validation.ParseableEnum):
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


class AppointmentStatus(validation.ParseableEnum):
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
    validation.ensure_transition(current, target, APPOINTMENT_TRANSITIONS, entity="appointment")


def lead_days_between(booked_at: datetime, starts_at: datetime) -> int:
    """Whole calendar days between booking and appointment dates."""
    return (starts_at.date() - booked_at.date()).days


@dataclass(frozen=True)
class Appointment(Noted):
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

    @property
    def ends_at(self) -> datetime:
        """When the chair is freed: start plus the kind's chair time."""
        return self.starts_at + timedelta(minutes=kind_policy(self.kind).chair_minutes)

    @property
    def weight(self) -> Fraction:
        return place_weight(self.kind)


def check_prior_counts(prior_no_shows: int, prior_attended: int) -> None:
    """Bound the stored no-show history counts a booking snapshots."""
    validation.require_int_range(prior_no_shows, "prior_no_shows", minimum=0, maximum=10_000)
    validation.require_int_range(prior_attended, "prior_attended", minimum=0, maximum=10_000)


def check_no_show_score(score: int) -> int:
    """Bound a no-show score to the exact 0-100 scale it is stored on."""
    return validation.require_int_range(score, "no_show_score", minimum=0, maximum=100)


def validate_appointment(appointment: Appointment) -> Appointment:
    """Normalise a booking, refusing an inconsistent factor snapshot."""
    appointment_id = validation.require_identifier(appointment.appointment_id, "appointment_id")
    plan_id = validation.require_identifier(appointment.plan_id, "plan_id")
    donor_id = validation.require_identifier(appointment.donor_id, "donor_id")
    actor = validation.require_text(appointment.actor, "actor")
    require_all_aware(appointment.starts_at, appointment.booked_at,
                      message="appointment times must carry a timezone")
    if appointment.booked_at > appointment.starts_at:
        reject("booking time is after the appointment start", "booked_after_start")
    if appointment.lead_days != lead_days_between(appointment.booked_at, appointment.starts_at):
        reject("lead_days does not match booked_at and starts_at", "lead_days_mismatch")
    check_prior_counts(appointment.prior_no_shows, appointment.prior_attended)
    check_no_show_score(appointment.no_show_score)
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

    def add(code: str, reassess_on: date | None = None) -> None:
        reasons.append(code)
        if reassess_on is not None:
            reassess.append(reassess_on)

    if donor.permanently_deferred:
        add("permanently_deferred")
    if donor.deferred_until is not None and on < donor.deferred_until:
        add("temporarily_deferred", donor.deferred_until)
    age = donor.age_on(on)
    if age < limits.min_age_years:
        add("under_minimum_age")
    elif age > limits.max_age_years:
        add("over_maximum_age")
    if donor.weight_kg is None:
        add("weight_not_recorded")
    elif donor.weight_kg < limits.min_weight_kg:
        add("under_minimum_weight")
    earliest: date | None = None
    if last_relevant_on is not None:
        earliest = last_relevant_on + timedelta(days=kind_policy(kind).interval_days)
        if on < earliest:
            add("interval_not_met", earliest)
    if kind is DonationType.PLATELET_APHERESIS and \
            platelet_donations_last_year >= limits.max_platelet_donations_per_year:
        add("platelet_annual_limit_reached")
    return BookingEligibility(
        eligible=not reasons, reason_codes=tuple(reasons),
        reassess_on=max(reassess) if reassess and not donor.permanently_deferred else None,
        earliest_on=earliest)
