"""Factories for appointment tests, shared by domain/store/CLI suites."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timezone
from typing import Any

from veinline.appointments import (
    Appointment,
    AppointmentStatus,
    ReminderChannel,
    SessionPlan,
)
from veinline.donations import DonationType
from veinline.retention import DistanceBand

PLAN_DAY = date(2027, 1, 11)
PLAN_START = datetime(2027, 1, 11, 9, 0, tzinfo=timezone.utc)
BOOKED_AT = datetime(2027, 1, 4, 9, 0, tzinfo=timezone.utc)


def make_plan(**changes: Any) -> SessionPlan:
    """A 09:00-17:00 plan: 10 chairs, 4 nurses, 2 screeners, 2 officers."""
    plan = SessionPlan(
        plan_id="PLAN-1", site_name="Cairo centre", session_date=PLAN_DAY,
        starts_at=datetime.combine(PLAN_DAY, time(9, 0), tzinfo=timezone.utc),
        ends_at=datetime(2027, 1, 11, 17, 0, tzinfo=timezone.utc),
        chairs=10, nurses=4, screeners=2, medical_officers=2,
        slot_minutes=15, overbook_percent=10, actor="nurse-1")
    return replace(plan, **changes)


def make_appointment(**changes: Any) -> Appointment:
    """A booked whole-blood appointment at 09:00 on the plan day."""
    appointment = Appointment(
        appointment_id="APT-1", plan_id="PLAN-1", donor_id="D-1",
        kind=DonationType.WHOLE_BLOOD,
        starts_at=PLAN_START,
        booked_at=BOOKED_AT, status=AppointmentStatus.BOOKED,
        distance_band=DistanceBand.NEAR, reminder_channel=ReminderChannel.SMS,
        lead_days=7, prior_no_shows=0, prior_attended=0, first_time=True,
        no_show_score=29, actor="nurse-1")
    return replace(appointment, **changes)
