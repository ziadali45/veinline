"""Appointment store: plans, booking decisions, snapshots, audit."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from appointments_helpers import BOOKED_AT, PLAN_START, make_plan
from conftest import ACTOR, make_donor, refused, seed_donation
from veinline.appointments import AppointmentStatus, BookingOutcomeKind, ReminderChannel
from veinline.appointments_store import AppointmentStore
from veinline.donations import DonationType
from veinline.retention import DistanceBand
from veinline.store import Store

START = PLAN_START


def _tiny_plan(store: Store) -> AppointmentStore:
    """One-place plan 09:00-10:00 so full/waitlist paths are reachable."""
    tiny = AppointmentStore(store)
    tiny.create_plan(make_plan(
        ends_at=START + timedelta(hours=1), chairs=1, nurses=1, screeners=4,
        medical_officers=1, overbook_percent=0), actor=ACTOR)
    return tiny


def _book(appointments: AppointmentStore, appointment_id: str, donor_id: str,
          **changes: Any) -> Any:
    request: dict[str, Any] = {
        "appointment_id": appointment_id, "plan_id": "PLAN-1", "donor_id": donor_id,
        "kind": DonationType.WHOLE_BLOOD, "starts_at": START, "booked_at": BOOKED_AT,
        "distance_band": DistanceBand.NEAR, "reminder_channel": ReminderChannel.SMS,
        "allow_waitlist": False, "actor": ACTOR}
    request.update(changes)
    return appointments.book(**request)


def test_create_plan_refuses_site_overlap_and_duplicates(store: Store) -> None:
    appointments = AppointmentStore(store)
    created = appointments.create_plan(make_plan(site_name=" Cairo centre "), actor=ACTOR)
    assert created.site_name == "Cairo centre" and created.actor == ACTOR
    refused("duplicate_plan", lambda: appointments.create_plan(make_plan(), actor=ACTOR))
    refused("plan_overlap", lambda: appointments.create_plan(
        make_plan(plan_id="PLAN-2", site_name="cairo CENTRE"), actor=ACTOR))
    assert [plan.plan_id for plan in appointments.list_plans()] == ["PLAN-1"]
    refused("plan_not_found", lambda: appointments.get_plan("PLAN-X"))


def test_book_confirms_with_score_snapshot_reminders_and_audit(store_with_donor: Store) -> None:
    appointments = _tiny_plan(store_with_donor)
    result = _book(appointments, "APT-1", "D-1")
    assert result.confirmed and result.appointment is not None
    stored = result.appointment
    # First-time donor, 7-day lead, near, SMS, Monday 09:00: 10+15+4.
    assert (stored.no_show_score, stored.first_time, stored.lead_days) == (29, True, 7)
    assert stored.status is AppointmentStatus.BOOKED
    assert [reminder.kind.value for reminder in result.reminders] == [
        "confirmation", "two_days_before", "day_of"]
    rows = store_with_donor.query(
        "SELECT action, actor FROM audit_log WHERE entity_type = 'appointment'")
    assert [(row["action"], row["actor"]) for row in rows] == [("appointment.booked", ACTOR)]


def test_book_full_refuses_or_waitlists_without_writing_refusal(store_with_donor: Store) -> None:
    tiny = _tiny_plan(store_with_donor)
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR)
    store_with_donor.add_donor(make_donor("D-3"), actor=ACTOR)
    assert _book(tiny, "APT-1", "D-1").confirmed
    later = START + timedelta(minutes=15)
    refused_result = _book(tiny, "APT-2", "D-2", starts_at=later)
    assert refused_result.decision.outcome is BookingOutcomeKind.REFUSED
    assert "session_full" in refused_result.decision.reason_codes
    assert refused_result.appointment is None
    waiting = _book(tiny, "APT-2", "D-2", starts_at=later, allow_waitlist=True)
    assert waiting.decision.outcome is BookingOutcomeKind.WAITLISTED
    assert waiting.waitlist_position == 1
    assert waiting.appointment is not None
    assert waiting.appointment.status is AppointmentStatus.WAITLISTED
    refused("duplicate_active_appointment",
            lambda: _book(tiny, "APT-3", "D-2", starts_at=later))


def test_book_ineligible_interval_writes_nothing(store_with_donor: Store) -> None:
    appointments = AppointmentStore(store_with_donor)
    appointments.create_plan(make_plan(), actor=ACTOR)
    seed_donation(store_with_donor, "DON-1",
                  collected_at=datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc))
    result = _book(appointments, "APT-1", "D-1", allow_waitlist=True)
    assert result.decision.outcome is BookingOutcomeKind.REFUSED
    assert result.decision.reason_codes == ("interval_not_met",)
    assert result.eligibility.earliest_on is not None
    assert result.eligibility.earliest_on.isoformat() == "2027-03-14"
    assert appointments.plan_appointments("PLAN-1") == ()


def test_book_refuses_off_grid_and_past_window_starts(store_with_donor: Store) -> None:
    off_grid = _tiny_plan(store_with_donor)
    refused("start_not_on_slot_grid", lambda: _book(
        off_grid, "APT-1", "D-1", starts_at=START + timedelta(minutes=7)))
    refused("appointment_ends_after_session", lambda: _book(
        off_grid, "APT-1", "D-1", starts_at=START + timedelta(minutes=45)))
    refused("donor_not_found", lambda: _book(off_grid, "APT-1", "D-X"))
    refused("blank_actor", lambda: _book(off_grid, "APT-1", "D-1", actor="  "))


def test_donor_cannot_double_book_across_plans(store_with_donor: Store) -> None:
    cross = AppointmentStore(store_with_donor)
    cross.create_plan(make_plan(), actor=ACTOR)
    cross.create_plan(make_plan(plan_id="PLAN-2", site_name="Giza centre"), actor=ACTOR)
    first_booking = _book(cross, "APT-1", "D-1")
    assert first_booking.confirmed
    refused("donor_double_booked", lambda: _book(
        cross, "APT-2", "D-1", plan_id="PLAN-2",
        starts_at=START + timedelta(minutes=15)))
