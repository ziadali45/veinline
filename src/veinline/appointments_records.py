"""Appointment reminder, booking, and summary records.

Split from veinline.appointments_store, which keeps the store and
re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline import appointments as appt
from veinline.validation import ParseableEnum


class ReminderStatus(ParseableEnum):
    SCHEDULED = "scheduled"
    CANCELLED = "cancelled"  # booking cancelled before sending


@dataclass(frozen=True)
class AppointmentReminder:
    """One scheduled reminder, mirroring ``appointment_reminders``."""

    reminder_id: str
    appointment_id: str
    kind: appt.ReminderKind
    channel: appt.ReminderChannel
    remind_at: datetime
    status: ReminderStatus
    actor: str
    notes: str = ""


@dataclass(frozen=True)
class BookingResult:
    decision: appt.BookingDecision
    eligibility: appt.BookingEligibility
    appointment: appt.Appointment | None
    reminders: tuple[AppointmentReminder, ...] = ()
    waitlist_position: int | None = None

    @property
    def confirmed(self) -> bool:
        return self.decision.outcome is appt.BookingOutcomeKind.CONFIRMED


@dataclass(frozen=True)
class CancelResult:
    cancelled: appt.Appointment
    promoted: tuple[appt.Appointment, ...] = ()


@dataclass(frozen=True)
class AppointmentSummary:
    """One plan's exact position: capacity, load, expectation, queue."""

    plan: appt.SessionPlan
    as_of: datetime
    capacities: tuple[appt.CapacityBreakdown, ...]
    counts: dict[str, int]
    confirmed_weight: Fraction
    remaining_places: Fraction
    expected_attendance: Fraction
    expected_no_shows: Fraction
    utilisation: Fraction | None
    waitlist: tuple[appt.Appointment, ...]
    reminders_due: int

    @property
    def needs_action(self) -> bool:
        """Expected attendance above real places: overbooking bit."""
        return self.expected_attendance > appt.capacity_places(self.plan)


