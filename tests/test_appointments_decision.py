"""Booking decision: concurrency caps, waitlist, reminder schedule."""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

from appointments_helpers import BOOKED_AT, PLAN_START, make_appointment, make_plan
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
    remaining_places,
    reminder_schedule,
    waitlist_order,
    waitlist_position,
)
from veinline.donations import DonationType

START = PLAN_START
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


def test_concurrency_ignores_cancelled_and_waitlisted_bookings() -> None:
    plan = make_plan(chairs=1, nurses=1, screeners=4, medical_officers=1)
    inactive = (make_appointment(appointment_id="APT-X",
                                 status=AppointmentStatus.CANCELLED),
                make_appointment(appointment_id="APT-Y",
                                 status=AppointmentStatus.WAITLISTED))
    state = check_concurrency(plan, inactive, make_appointment())
    assert state.fits and state.chair_peak == 0 and state.slot_starts == 0


def test_decide_booking_reports_every_capacity_reason() -> None:
    plan = make_plan(chairs=1, nurses=1, screeners=4, medical_officers=1,
                     ends_at=START + timedelta(hours=1), overbook_percent=0)
    existing = (make_appointment(appointment_id="APT-A"),)
    candidate = make_appointment(appointment_id="APT-B", donor_id="D-2")
    decision = decide_booking(plan, existing, candidate, ELIGIBLE,
                              allow_waitlist=True)
    assert decision.outcome is BookingOutcomeKind.WAITLISTED
    assert decision.reason_codes == ("chair_capacity_full_at_slot",
                                     "nurse_capacity_full_at_slot",
                                     "slot_start_capacity_full", "session_full")
    assert decision.concurrency.chair_peak == 1


def test_reminder_schedule_for_high_score_adds_day_before() -> None:
    booked = START - timedelta(days=10)
    schedule = reminder_schedule(booked, START, ReminderChannel.POST, 75)
    kinds = [slot.kind for slot in schedule]
    assert kinds == [ReminderKind.CONFIRMATION, ReminderKind.WEEK_BEFORE,
                     ReminderKind.TWO_DAYS_BEFORE, ReminderKind.DAY_BEFORE,
                     ReminderKind.DAY_OF]
    assert all(slot.channel is ReminderChannel.POST for slot in schedule)
    assert schedule[1].remind_at == START - timedelta(days=7)
    assert schedule[-1].remind_at == START - timedelta(hours=3)


def test_expected_attendance_of_empty_plan_is_zero() -> None:
    assert expected_attendance(()) == Fraction(0)
    assert expected_no_shows(()) == Fraction(0)
    assert confirmed_weight(()) == Fraction(0)


def test_remaining_places_tracks_weighted_bookings() -> None:
    plan = make_plan(overbook_percent=0)
    booked = (make_appointment(appointment_id="APT-W1"),
              make_appointment(appointment_id="APT-W2",
                               kind=DonationType.PLASMA_APHERESIS))
    # Baseline 96 places less weights 1 and 4/3 leaves 281/3.
    assert remaining_places(plan, booked) == Fraction(281, 3)
    assert remaining_places(plan, ()) == Fraction(96)
