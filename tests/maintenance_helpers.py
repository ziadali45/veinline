"""Factories for equipment-maintenance tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from consumables_helpers import make_equipment
from veinline.equipment import EquipmentKind
from veinline.maintenance import (
    Breakdown,
    BreakdownSeverity,
    CoverageLevel,
    FailureMode,
    MaintenanceTaskKind,
    ServiceContract,
    SparePart,
    build_schedule,
)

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
    return Breakdown(
        breakdown_id=breakdown_id, equipment_id=equipment_id,
        failure_mode=mode or FailureMode.MECHANICAL,
        severity=severity or BreakdownSeverity.MAJOR, reported_at=reported_at,
        responded_at=(reported_at + timedelta(minutes=responded_minutes)
                      if responded_minutes is not None else None),
        restored_at=(reported_at + timedelta(minutes=minutes)
                     if minutes is not None else None),
        root_cause=root_cause, actor="engineer-1")


def make_part(part_id: str = "PART-1", *, quantity: int = 1, reorder: int = 2):
    return SparePart(part_id=part_id, equipment_kind=EquipmentKind.ANALYSER,
                     part_code="LAMP-9", description="analyser lamp",
                     quantity_on_hand=quantity, reorder_level=reorder,
                     unit_cost_minor=4500, lead_time_days=7, actor="engineer-1")


def make_contract(contract_id: str = "CON-1", *, equipment_id: str = "EQ-1"):
    return ServiceContract(contract_id=contract_id, equipment_id=equipment_id,
                           provider="Acme Medical", coverage_level=CoverageLevel.FULL,
                           starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31),
                           response_hours=4, preventive_visits_per_year=4,
                           annual_cost_minor=1200000, actor="engineer-1")
