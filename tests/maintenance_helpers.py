"""Factories for equipment-maintenance tests."""

from __future__ import annotations

from datetime import date, datetime, timezone

from consumables_helpers import make_equipment
from veinline.equipment import EquipmentKind
from veinline.maintenance import MaintenanceTaskKind, build_schedule

ON = date(2026, 12, 24)
AT = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)


def make_schedule(schedule_id: str = "SCH-1", *, kind: EquipmentKind = EquipmentKind.ANALYSER,
                  task: MaintenanceTaskKind = MaintenanceTaskKind.PREVENTIVE,
                  last_done_on: date = date(2026, 11, 24)):
    equipment = make_equipment(kind=kind, calibration_due=date(2027, 3, 31))
    return build_schedule(schedule_id, equipment, task, last_done_on, actor="engineer-1")


def make_breakdown(breakdown_id: str = "BRK-1", *, equipment_id: str = "EQ-1",
                   reported_at: datetime = AT, minutes: int | None = 90,
                   severity=None, mode=None, responded_minutes: int | None = 30,
                   root_cause: str = "worn bearing"):
    from datetime import timedelta

    from veinline.maintenance import Breakdown, BreakdownSeverity, FailureMode
    return Breakdown(
        breakdown_id=breakdown_id, equipment_id=equipment_id,
        failure_mode=mode or FailureMode.MECHANICAL,
        severity=severity or BreakdownSeverity.MAJOR, reported_at=reported_at,
        responded_at=(reported_at + timedelta(minutes=responded_minutes)
                      if responded_minutes is not None else None),
        restored_at=(reported_at + timedelta(minutes=minutes)
                     if minutes is not None else None),
        root_cause=root_cause, actor="engineer-1")
