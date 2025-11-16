"""Waitlist promotion, outcomes, and the exact plan summary."""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

from appointments_helpers import BOOKED_AT, make_plan
from conftest import ACTOR, make_donor, refused
from test_appointments_store import START, _book, _tiny_plan
from veinline.appointments import AppointmentStatus, ReminderChannel
from veinline.appointments_store import AppointmentStore, ReminderStatus
from veinline.donations import DonationType
from veinline.retention import DistanceBand
from veinline.store import Store


def _seed_queue(store: Store) -> AppointmentStore:
    """Tiny one-place plan: D-1 confirmed, D-2 and D-3 waitlisted."""
    appointments = _tiny_plan(store)
    store.add_donor(make_donor("D-2"), actor=ACTOR)
    store.add_donor(make_donor("D-3"), actor=ACTOR)
    assert _book(appointments, "APT-1", "D-1").confirmed
    later = START + timedelta(minutes=15)
    assert _book(appointments, "APT-2", "D-2", starts_at=later,
                 allow_waitlist=True).waitlist_position == 1
    assert _book(appointments, "APT-3", "D-3", starts_at=later,
                 booked_at=BOOKED_AT + timedelta(days=1),
                 allow_waitlist=True).waitlist_position == 2
    return appointments


def test_cancel_promotes_head_of_waitlist_and_cancels_reminders(
        store_with_donor: Store) -> None:
    appointments = _seed_queue(store_with_donor)
    result = appointments.cancel("APT-1", actor=ACTOR)
    assert result.cancelled.status is AppointmentStatus.CANCELLED
    assert [item.appointment_id for item in result.promoted] == ["APT-2"]
    assert appointments.get_appointment("APT-2").status is AppointmentStatus.BOOKED
    assert appointments.get_appointment("APT-3").status is AppointmentStatus.WAITLISTED
    cancelled = appointments.list_reminders(appointment_id="APT-1",
                                            status=ReminderStatus.CANCELLED)
    assert len(cancelled) == 3
    actions = [row["action"] for row in store_with_donor.query(
        "SELECT action FROM audit_log WHERE entity_type = 'appointment'"
        " ORDER BY rowid")]
    assert actions[-2:] == ["appointment.cancelled", "appointment.promoted"]
    refused("invalid_appointment_transition",
            lambda: appointments.cancel("APT-1", actor=ACTOR))


def test_mark_outcome_feeds_prior_counts(store_with_donor: Store) -> None:
    appointments = AppointmentStore(store_with_donor)
    appointments.create_plan(make_plan(), actor=ACTOR)
    assert _book(appointments, "APT-1", "D-1").confirmed
    outcome = appointments.mark_outcome("APT-1", AppointmentStatus.NO_SHOW,
                                        actor=ACTOR)
    assert outcome.status is AppointmentStatus.NO_SHOW
    refused("bad_appointment_outcome", lambda: appointments.mark_outcome(
        "APT-1", AppointmentStatus.BOOKED, actor=ACTOR))
    rebooked = appointments.book(
        appointment_id="APT-2", plan_id="PLAN-1", donor_id="D-1",
        kind=DonationType.WHOLE_BLOOD, starts_at=START + timedelta(minutes=15),
        booked_at=BOOKED_AT, distance_band=DistanceBand.NEAR,
        reminder_channel=ReminderChannel.SMS, allow_waitlist=False, actor=ACTOR)
    assert rebooked.appointment is not None
    # History now 1 no-show of 1: base 10 + 40 + first-time 15 + lead 4.
    assert rebooked.appointment.prior_no_shows == 1
    assert rebooked.appointment.no_show_score == 69


def test_summary_exact_load_expectation_and_due_reminders(
        store_with_donor: Store) -> None:
    appointments = _seed_queue(store_with_donor)
    summary = appointments.summary("PLAN-1", as_of=BOOKED_AT)
    assert summary.counts == {"booked": 1, "waitlisted": 2}
    assert summary.confirmed_weight == Fraction(1)
    assert summary.remaining_places == Fraction(0)
    # Confirmed score 29: expected attendance 71/100 of one place.
    assert summary.expected_attendance == Fraction(71, 100)
    assert summary.expected_no_shows == Fraction(29, 100)
    assert summary.utilisation == Fraction(1)
    assert [item.appointment_id for item in summary.waitlist] == ["APT-2", "APT-3"]
    assert summary.reminders_due == 2  # confirmations booked by as-of
    assert not summary.needs_action
    whole = summary.capacities[0]
    assert whole.kind is DonationType.WHOLE_BLOOD and whole.capacity == 1
