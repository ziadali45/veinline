"""Store: schedules, completions, calibration, breakdowns, parts."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import ACTOR, refused
from consumables_helpers import make_equipment
from maintenance_helpers import ON
from veinline.equipment import CheckOutcome, EquipmentKind, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.maintenance import MaintenanceTaskKind, ScheduleState
from veinline.maintenance_store import MaintenanceStore
from veinline.store import Store


@pytest.fixture()
def maintenance(store: Store) -> MaintenanceStore:
    EquipmentStore(store).add_equipment(
        make_equipment(kind=EquipmentKind.ANALYSER, serial_number="AN-1"), actor=ACTOR)
    EquipmentStore(store).add_equipment(
        make_equipment("EQ-2", kind=EquipmentKind.FRIDGE, serial_number="FR-1",
                       calibration_due=None), actor=ACTOR)
    return MaintenanceStore(store)


def test_plan_schedule_derives_interval_and_audits(maintenance: MaintenanceStore,
                                                   store: Store) -> None:
    schedule = maintenance.plan_schedule("SCH-1", "EQ-1", MaintenanceTaskKind.PREVENTIVE,
                                         date(2026, 11, 24), actor=ACTOR)
    assert (schedule.interval_days, schedule.next_due_on) == (30, ON)
    assert maintenance.get_schedule("SCH-1") == schedule
    assert maintenance.list_schedules(equipment_id="EQ-1") == (schedule,)
    assert maintenance.list_schedules(equipment_id="EQ-2") == ()
    trail = store.audit_trail("maintenance", "SCH-1")
    assert trail[-1]["action"] == "maintenance.schedule_planned"
    refused("duplicate_schedule", lambda: maintenance.plan_schedule(
        "SCH-1", "EQ-2", MaintenanceTaskKind.PREVENTIVE, ON, actor=ACTOR))
    refused("duplicate_schedule_task", lambda: maintenance.plan_schedule(
        "SCH-2", "EQ-1", MaintenanceTaskKind.PREVENTIVE, ON, actor=ACTOR))
    refused("calibration_not_required", lambda: maintenance.plan_schedule(
        "SCH-3", "EQ-2", MaintenanceTaskKind.CALIBRATION, ON, actor=ACTOR))
    refused("equipment_not_found", lambda: maintenance.plan_schedule(
        "SCH-4", "EQ-9", MaintenanceTaskKind.PREVENTIVE, ON, actor=ACTOR))
    refused("blank_actor", lambda: maintenance.plan_schedule(
        "SCH-5", "EQ-1", MaintenanceTaskKind.CALIBRATION, ON, actor=" "))


def test_schedule_report_and_calibration_worst_first(maintenance: MaintenanceStore) -> None:
    maintenance.plan_schedule("SCH-1", "EQ-1", MaintenanceTaskKind.PREVENTIVE,
                              date(2026, 11, 20), actor=ACTOR)  # due 2026-12-20
    maintenance.plan_schedule("SCH-2", "EQ-2", MaintenanceTaskKind.PREVENTIVE,
                              date(2026, 12, 1), actor=ACTOR)
    rows = maintenance.schedule_report(ON)
    assert [(row.schedule.schedule_id, row.state) for row in rows] == [
        ("SCH-1", ScheduleState.OVERDUE_BEYOND_GRACE), ("SCH-2", ScheduleState.SCHEDULED)]
    calibration = maintenance.calibration(ON)
    assert [(row.equipment_id, row.days_until_due) for row in calibration] == [("EQ-1", 97)]


def test_complete_pass_advances_schedule_and_register(maintenance: MaintenanceStore,
                                                      store: Store) -> None:
    maintenance.plan_schedule("SCH-1", "EQ-1", MaintenanceTaskKind.CALIBRATION,
                              date(2026, 9, 25), actor=ACTOR)
    done = maintenance.complete_schedule("SCH-1", CheckOutcome.PASS, ON, actor=ACTOR,
                                         notes="within spec")
    assert done.completion_id == "CMP-SCH-1-1"
    assert done.next_due_on == date(2027, 3, 24)  # analyser calibration 90 days
    schedule = maintenance.get_schedule("SCH-1")
    assert (schedule.last_done_on, schedule.next_due_on) == (ON, date(2027, 3, 24))
    equipment = EquipmentStore(store).get_equipment("EQ-1")
    assert equipment.calibration_due == date(2027, 3, 24)
    assert equipment.status is EquipmentStatus.IN_SERVICE
    assert [row.completion_id for row in maintenance.completions_for("SCH-1")] == [
        done.completion_id]
    assert store.audit_trail("maintenance", "SCH-1")[-1]["action"] == \
        "maintenance.calibration_pass"


def test_complete_fail_quarantines_and_keeps_due(maintenance: MaintenanceStore,
                                                 store: Store) -> None:
    maintenance.plan_schedule("SCH-1", "EQ-1", MaintenanceTaskKind.PREVENTIVE,
                              date(2026, 11, 24), actor=ACTOR)
    done = maintenance.complete_schedule("SCH-1", CheckOutcome.FAIL, ON, actor=ACTOR)
    assert done.next_due_on == ON
    assert maintenance.get_schedule("SCH-1").next_due_on == ON
    equipment = EquipmentStore(store).get_equipment("EQ-1")
    assert equipment.status is EquipmentStatus.MAINTENANCE
    assert equipment.maintenance_due == date(2027, 1, 15)
    refused("schedule_not_found", lambda: maintenance.complete_schedule(
        "SCH-9", CheckOutcome.PASS, ON, actor=ACTOR))
