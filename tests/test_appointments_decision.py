"""Booking decision: concurrency caps, waitlist, reminder schedule."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction

from appointments_helpers import BOOKED_AT, make_appointment, make_plan
from veinline.appointments import (
    AppointmentStatus,
    BookingEligibility,
    BookingOutcomeKind,
    ReminderChannel,
    ReminderKind,
    check_concurrency,
    confirmed_weight,
    decide_booking,
    expected_attendance,
    expected_no_shows,
    reminder_schedule,
    waitlist_order,
    waitlist_position,
)
from veinline.donations import DonationType

START = datetime(2027, 1, 11, 9, 0, tzinfo=timezone.utc)
ELIGIBLE = BookingEligibility(eligible=True)


def _booked(count: int, **changes: object) -> tuple[object, ...]:
    return tuple(make_appointment(appointment_id=f"APT-{index}", **changes)
                 for index in range(count))


def test_slot_start_capacity_binds_before_chairs() -> None:
    plan = make_plan()  # slot capacity 3, chairs 10, nurses 4
    state = check_concurrency(plan, _booked(3), make_appointment())  # type: ignore[arg-type]
    assert state.slot_starts == 3 and not state.fits
    assert state.reason_codes == ("slot_start_capacity_full",)
    assert check_concurrency(plan, _booked(2), make_appointment()).fits  # type: ignore[arg-type]


def test_chair_and_nurse_peaks_use_overlap_windows() -> None:
    plan = make_plan(chairs=2, nurses=1, screeners=30, medical_officers=1)
    existing = (make_appointment(appointment_id="APT-A"),
                make_appointment(appointment_id="APT-B",
                                 starts_at=START + timedelta(minutes=30)))
    candidate = make_appointment(appointment_id="APT-C",
                                 starts_at=START + timedelta(minutes=15))
    state = check_concurrency(plan, existing, candidate)
    assert state.chair_peak == 2 and state.nurse_peak == 1
    assert state.reason_codes == ("chair_capacity_full_at_slot",
                                  "nurse_capacity_full_at_slot")


def test_decide_booking_confirms_waitlists_and_refuses() -> None:
    plan = make_plan(chairs=1, nurses=1, screeners=1, medical_officers=1,
                     slot_minutes=60, overbook_percent=0)
    # Capacity: min(1*480//45, 1*480//20, 1*480//10) = 10 places.
    full = tuple(make_appointment(
        appointment_id=f"APT-{index}",
        starts_at=START + timedelta(hours=index % 8)) for index in range(10))
    candidate = make_appointment(appointment_id="APT-NEW",
                                 starts_at=START + timedelta(hours=7))
    refused_decision = decide_booking(plan, full, candidate, ELIGIBLE,
                                      allow_waitlist=False)
    assert refused_decision.outcome is BookingOutcomeKind.REFUSED
    assert "session_full" in refused_decision.reason_codes
    assert refused_decision.remaining_before == Fraction(0)
    waiting = decide_booking(plan, full, candidate, ELIGIBLE, allow_waitlist=True)
    assert waiting.outcome is BookingOutcomeKind.WAITLISTED
    empty = decide_booking(plan, (), candidate, ELIGIBLE, allow_waitlist=False)
    assert empty.outcome is BookingOutcomeKind.CONFIRMED and empty.reason_codes == ()


def test_ineligible_candidate_never_waitlists() -> None:
    ineligible = BookingEligibility(eligible=False, reason_codes=("interval_not_met",))
    decision = decide_booking(make_plan(), (), make_appointment(), ineligible,
                              allow_waitlist=True)
    assert decision.outcome is BookingOutcomeKind.REFUSED
    assert decision.reason_codes == ("interval_not_met",)


def test_weighted_places_and_expected_attendance_are_exact() -> None:
    booked = (make_appointment(appointment_id="APT-A", no_show_score=25),
              make_appointment(appointment_id="APT-B", kind=DonationType.PLATELET_APHERESIS,
                               no_show_score=50),
              make_appointment(appointment_id="APT-C", status=AppointmentStatus.CANCELLED,
                               no_show_score=90))
    assert confirmed_weight(booked) == Fraction(3)
    assert expected_attendance(booked) == Fraction(5, 4)
    assert expected_no_shows(booked) == Fraction(3, 4)


def test_waitlist_order_is_request_then_score_then_id() -> None:
    later = make_appointment(appointment_id="APT-L", status=AppointmentStatus.WAITLISTED,
                             booked_at=BOOKED_AT + timedelta(days=1), lead_days=6,
                             no_show_score=10)
    risky = make_appointment(appointment_id="APT-R", status=AppointmentStatus.WAITLISTED,
                             no_show_score=80)
    steady = make_appointment(appointment_id="APT-S", status=AppointmentStatus.WAITLISTED,
                              no_show_score=20)
    ordered = waitlist_order((later, risky, steady, make_appointment()))
    assert [item.appointment_id for item in ordered] == ["APT-S", "APT-R", "APT-L"]
    assert waitlist_position((later, risky, steady), "APT-R") == 2
    assert waitlist_position((steady,), "APT-UNKNOWN") is None


def test_reminder_schedule_exact_instants() -> None:
    booked_early = BOOKED_AT - timedelta(days=1)
    schedule = reminder_schedule(booked_early, START, ReminderChannel.SMS, 29)
    assert [(slot.kind, slot.remind_at) for slot in schedule] == [
        (ReminderKind.CONFIRMATION, booked_early),
        (ReminderKind.WEEK_BEFORE, START - timedelta(days=7)),
        (ReminderKind.TWO_DAYS_BEFORE, START - timedelta(days=2)),
        (ReminderKind.DAY_OF, START - timedelta(hours=3)),
    ]
    high = reminder_schedule(BOOKED_AT, START, ReminderChannel.EMAIL, 50)
    assert ReminderKind.DAY_BEFORE in [slot.kind for slot in high]
    assert reminder_schedule(BOOKED_AT, START, ReminderChannel.NONE, 90) == ()


def test_reminders_at_or_before_booking_are_dropped() -> None:
    booked_late = START - timedelta(hours=2)
    schedule = reminder_schedule(booked_late, START, ReminderChannel.PHONE, 80)
    assert [slot.kind for slot in schedule] == [ReminderKind.CONFIRMATION]
