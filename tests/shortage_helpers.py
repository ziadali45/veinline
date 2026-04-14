"""Shared shortage fixtures: cells whose cover is hand-checked.

Red cells, O-, 40 issuable units at exactly 10/day is 4 days of
cover: amber (red below 3, amber below 5). 20 units is 2 days (red),
50 is exactly 5 (green, floors are exclusive), 60 is 6 (green and
past the 5 + 1 exit threshold for leaving amber).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.shortage import (
    ActionKind,
    AlertLevel,
    ShortageAction,
    ShortageAssessment,
    cover_days,
    effective_level,
    raw_level,
)

AT = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def make_assessment(assessment_id: str = "SH-1", *, available_units: int = 40,
                    daily_use: Fraction = Fraction(10),
                    component_type: ComponentType = ComponentType.RED_CELLS,
                    blood_group: BloodGroup = BloodGroup.O_NEG,
                    site_name: str = "Central", previous: AlertLevel | None = None,
                    actor: str = "ops-1", notes: str = "") -> ShortageAssessment:
    cover = cover_days(available_units, daily_use)
    return ShortageAssessment(
        assessment_id=assessment_id, site_name=site_name,
        component_type=component_type, blood_group=blood_group,
        available_units=available_units, daily_use=daily_use,
        previous_level=previous.value if previous else "",
        raw_level=raw_level(component_type, cover),
        level=effective_level(component_type, cover, previous),
        recorded_at=AT, actor=actor, notes=notes)


def changed(record: ShortageAssessment, **changes: object) -> ShortageAssessment:
    return replace(record, **changes)  # type: ignore[arg-type]


def make_action(action_id: str = "ACT-1", assessment_id: str = "SH-1",
                **changes: object) -> ShortageAction:

    action = ShortageAction(
        action_id=action_id, assessment_id=assessment_id,
        kind=ActionKind.TARGETED_GROUP_APPEAL, units=10,
        recorded_at=AT, actor="ops-1")
    return replace(action, **changes)  # type: ignore[arg-type]
