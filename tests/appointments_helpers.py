"""Factories for appointment tests, shared by domain/store/CLI suites."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any

from veinline.appointments import SessionPlan

PLAN_DAY = date(2027, 1, 11)
BOOKED_AT = datetime(2027, 1, 4, 9, 0, tzinfo=timezone.utc)


def make_plan(**changes: Any) -> SessionPlan:
    """A 09:00-17:00 plan: 10 chairs, 4 nurses, 2 screeners, 2 officers."""
    plan = SessionPlan(
        plan_id="PLAN-1", site_name="Cairo centre", session_date=PLAN_DAY,
        starts_at=datetime(2027, 1, 11, 9, 0, tzinfo=timezone.utc),
        ends_at=datetime(2027, 1, 11, 17, 0, tzinfo=timezone.utc),
        chairs=10, nurses=4, screeners=2, medical_officers=2,
        slot_minutes=15, overbook_percent=10, actor="nurse-1")
    return replace(plan, **changes)
