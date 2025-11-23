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
