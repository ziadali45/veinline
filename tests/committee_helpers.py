"""Factories for transfusion committee tests."""
from __future__ import annotations

from datetime import date

from veinline.committee import (
    STANDING_AGENDA,
    ActionPriority,
    CommitteeAction,
    CommitteeMeeting,
)


def make_meeting(meeting_id: str = "HTC-1", **overrides: object) -> CommitteeMeeting:
    values: dict[str, object] = {
        "meeting_id": meeting_id, "hospital_id": "H-1", "held_on": date(2027, 1, 15),
        "cadence_months": 3, "chair": "Dr Example", "attendees": 8, "quorum": 5,
        "agenda_items": STANDING_AGENDA, "period_start": date(2026, 10, 1),
        "period_end": date(2026, 12, 31), "issued_units": 200, "wasted_units": 6,
        "crossmatched_units": 240, "transfused_units": 160,
        "transfusion_episodes": 100, "single_unit_episodes": 70}
    values.update(overrides)
    return CommitteeMeeting(**values)  # type: ignore[arg-type]


def make_action(action_id: str = "ACT-1", **overrides: object) -> CommitteeAction:
    values: dict[str, object] = {
        "action_id": action_id, "meeting_id": "HTC-1", "hospital_id": "H-1",
        "title": "Reduce red-cell wastage", "owner": "lab-manager",
        "priority": ActionPriority.ROUTINE, "opened_on": date(2027, 1, 15),
        "due_on": date(2027, 2, 15)}
    values.update(overrides)
    return CommitteeAction(**values)  # type: ignore[arg-type]
