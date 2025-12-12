"""Apheresis machines and appointment scheduling rules.

An appointment reserves one machine and one donor for a procedure of
fixed length. The pure rules here -- turnover-buffered overlap, the
booking horizon, the cancellation window, check-in timing, and donor
intervals -- are shared by the repository and CLI so each is defined
exactly once. Intervals reuse ``EligibilityPolicy`` where it has one
(platelet and whole-blood); plasma has none there, so this module
sets the repeat-plasma gap.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from veinline.donors import EligibilityPolicy
from veinline.failures import block, reject
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, ensure_transition, require_identifier, require_text

TURNOVER_MINUTES = 30
BOOKING_HORIZON_DAYS = 90
CANCELLATION_NOTICE_HOURS = 4
CHECK_IN_EARLY_MINUTES = 60
PLASMA_INTERVAL_DAYS = 7
DEFAULT_AVAILABLE_MINUTES = 480


class Procedure(ParseableEnum):
    PLATELET = "platelet"
    PLASMA = "plasma"
    RED_CELL_EXCHANGE = "red_cell_exchange"

    @property
    def duration_minutes(self) -> int:
        return _DURATIONS[self]


_DURATIONS = {Procedure.PLATELET: 90, Procedure.PLASMA: 60, Procedure.RED_CELL_EXCHANGE: 120}


class MachineStatus(ParseableEnum):
    ACTIVE = "active"
    MAINTENANCE = "maintenance"
    RETIRED = "retired"


MACHINE_TRANSITIONS: dict[MachineStatus, frozenset[MachineStatus]] = {
    MachineStatus.ACTIVE: frozenset({MachineStatus.MAINTENANCE, MachineStatus.RETIRED}),
    MachineStatus.MAINTENANCE: frozenset({MachineStatus.ACTIVE, MachineStatus.RETIRED}),
    MachineStatus.RETIRED: frozenset(),
}


class AppointmentStatus(ParseableEnum):
    BOOKED = "booked"
    CHECKED_IN = "checked_in"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    NO_SHOW = "no_show"

    @property
    def holds_slot(self) -> bool:
        """Booked, checked-in, and completed appointments occupy the machine."""
        return self in (AppointmentStatus.BOOKED, AppointmentStatus.CHECKED_IN,
                        AppointmentStatus.COMPLETED)


APPOINTMENT_TRANSITIONS: dict[AppointmentStatus, frozenset[AppointmentStatus]] = {
    AppointmentStatus.BOOKED: frozenset({AppointmentStatus.CHECKED_IN,
                                         AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW}),
    AppointmentStatus.CHECKED_IN: frozenset({AppointmentStatus.COMPLETED}),
    AppointmentStatus.COMPLETED: frozenset(),
    AppointmentStatus.CANCELLED: frozenset(),
    AppointmentStatus.NO_SHOW: frozenset(),
}


@dataclass(frozen=True)
class ApheresisMachine(Noted):
    machine_id: str
    site: str
    procedures: tuple[str, ...]
    status: MachineStatus = MachineStatus.ACTIVE

    def supports(self, procedure: Procedure) -> bool:
        return procedure.value in self.procedures


@dataclass(frozen=True)
class Appointment(Noted):
    appointment_id: str
    donor_id: str
    machine_id: str
    procedure: Procedure
    starts_at: datetime
    duration_minutes: int
    status: AppointmentStatus = AppointmentStatus.BOOKED

    @property
    def ends_at(self) -> datetime:
        return self.starts_at + timedelta(minutes=self.duration_minutes)

    @property
    def buffered_end(self) -> datetime:
        """End of the machine's claim, turnover cleaning included."""
        return self.ends_at + timedelta(minutes=TURNOVER_MINUTES)


def validate_machine(machine: ApheresisMachine) -> ApheresisMachine:
    """Normalise a machine, refusing unknown or repeated procedures."""
    if not machine.procedures:
        reject("a machine must support at least one procedure", "no_procedures")
    parsed = [Procedure.parse(name).value for name in machine.procedures]
    if len(set(parsed)) != len(parsed):
        reject("machine procedures must not repeat", "duplicate_procedure")
    return replace(machine, machine_id=require_identifier(machine.machine_id, "machine_id"),
                   site=require_text(machine.site, "site"), procedures=tuple(parsed),
                   notes=machine.notes.strip())


def validate_appointment(appointment: Appointment) -> Appointment:
    """Normalise an appointment; duration is fixed by the procedure."""
    require_aware(appointment.starts_at, message="appointment starts_at needs a timezone")
    expected = appointment.procedure.duration_minutes
    if appointment.duration_minutes != expected:
        reject(f"{appointment.procedure.value} runs {expected} minutes, "
               f"not {appointment.duration_minutes}", "duration_mismatch")
    if appointment.ends_at.date() != appointment.starts_at.date():
        reject("an appointment must end on the day it starts", "appointment_crosses_midnight")
    return replace(appointment,
                   appointment_id=require_identifier(appointment.appointment_id, "appointment_id"),
                   donor_id=require_identifier(appointment.donor_id, "donor_id"),
                   machine_id=require_identifier(appointment.machine_id, "machine_id"),
                   notes=appointment.notes.strip())


def ensure_machine_transition(current: MachineStatus, target: MachineStatus) -> None:
    ensure_transition(current, target, MACHINE_TRANSITIONS, entity="apheresis_machine")


def ensure_appointment_transition(current: AppointmentStatus, target: AppointmentStatus) -> None:
    ensure_transition(current, target, APPOINTMENT_TRANSITIONS, entity="apheresis_appointment")


def slots_clash(first: Appointment, second: Appointment) -> bool:
    """True when two appointments' buffered machine claims intersect.

    The turnover buffer trails each appointment, so a booking that
    starts exactly when the previous buffered claim ends is allowed,
    and one starting inside the buffer is not.
    """
    return first.starts_at < second.buffered_end and second.starts_at < first.buffered_end


def donor_clash(first: Appointment, second: Appointment) -> bool:
    """A donor cannot be in two chairs at once; no buffer applies."""
    return max(first.starts_at, second.starts_at) < min(first.ends_at, second.ends_at)


def check_booking_horizon(starts_at: datetime, now: datetime) -> None:
    require_aware(now, message="booking moment needs a timezone")
    if starts_at < now:
        block(f"appointment at {starts_at.isoformat()} is in the past", "appointment_in_past")
    if starts_at > now + timedelta(days=BOOKING_HORIZON_DAYS):
        block(f"appointments book at most {BOOKING_HORIZON_DAYS} days ahead",
              "beyond_booking_horizon")


def check_appointment_timing(appointment: Appointment, target: AppointmentStatus,
                             at: datetime) -> None:
    """Timing guard for one status move, beyond the transition table."""
    require_aware(at, message="status change moment needs a timezone")
    start, end = appointment.starts_at, appointment.ends_at
    if target is AppointmentStatus.CANCELLED:
        notice = start - timedelta(hours=CANCELLATION_NOTICE_HOURS)
        if at > notice:
            block(f"cancelling needs {CANCELLATION_NOTICE_HOURS} hours notice; "
                  f"the window closed at {notice.isoformat()}", "cancellation_window_closed")
    elif target is AppointmentStatus.CHECKED_IN:
        if at < start - timedelta(minutes=CHECK_IN_EARLY_MINUTES):
            block(f"check-in opens {CHECK_IN_EARLY_MINUTES} minutes before the start",
                  "check_in_too_early")
        if at > end:
            block("the appointment has already ended", "check_in_too_late")
    elif target is AppointmentStatus.COMPLETED and at < start:
        block("an appointment cannot complete before it starts", "complete_before_start")
    elif target is AppointmentStatus.NO_SHOW and at < start:
        block("a donor is not a no-show before the start", "no_show_before_start")


@dataclass(frozen=True)
class IntervalFacts:
    """Donor history the interval rules read, as of the appointment day."""

    last_whole_blood_on: date | None = None
    last_platelet_on: date | None = None
    last_plasma_on: date | None = None
    platelet_donations_last_year: int = 0


def _too_recent(on: date, last_on: date | None, days: int) -> bool:
    return last_on is not None and on < last_on + timedelta(days=days)


def interval_refusal(procedure: Procedure, on: date, facts: IntervalFacts,
                     policy: EligibilityPolicy | None = None) -> str | None:
    """Stable code when donor history forbids ``procedure`` on ``on``.

    Platelet and red-cell work follow the eligibility policy's
    platelet and whole-blood intervals (red-cell exchange loses red
    cells like a whole-blood donation); plasma follows this module's
    repeat gap. The platelet annual cap comes from the policy too.
    """
    rules = policy if policy is not None else EligibilityPolicy()
    if procedure is Procedure.PLATELET:
        if _too_recent(on, facts.last_platelet_on, rules.platelet_interval_days):
            return "platelet_interval_not_met"
        if facts.platelet_donations_last_year >= rules.max_platelet_donations_per_year:
            return "platelet_annual_limit_reached"
    elif procedure is Procedure.PLASMA:
        if _too_recent(on, facts.last_plasma_on, PLASMA_INTERVAL_DAYS):
            return "plasma_interval_not_met"
    elif _too_recent(on, facts.last_whole_blood_on, rules.whole_blood_interval_days):
        return "whole_blood_interval_not_met"
    return None


def interval_days_for(procedure: Procedure, policy: EligibilityPolicy | None = None) -> int:
    """Gap a procedure imposes around itself, for booked neighbours."""
    rules = policy or EligibilityPolicy()
    gaps = {Procedure.PLATELET: rules.platelet_interval_days,
            Procedure.PLASMA: PLASMA_INTERVAL_DAYS,
            Procedure.RED_CELL_EXCHANGE: rules.whole_blood_interval_days}
    return gaps[procedure]


def utilisation_percent(booked_minutes: int, available_minutes: int) -> float:
    if available_minutes < 1 or available_minutes > 24 * 60:
        reject("available minutes must be 1..1440", "bad_available_minutes")
    if booked_minutes < 0:
        reject("booked minutes cannot be negative", "negative_booked_minutes")
    return round(100.0 * booked_minutes / available_minutes, 1)
