"""Persistence for equipment maintenance management.

Every mutation is one audited transaction. Completing a schedule
and moving the asset register's due date are the same write, and an
open breakdown quarantines its asset in the write that ledgers it,
so the register never reads in-service for kit that is down or
past a failed check.
"""

from __future__ import annotations

from datetime import date, timedelta

from veinline.equipment import CheckOutcome, Equipment, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.failures import block
from veinline.maintenance import (
    CalibrationStanding,
    MaintenanceCompletion,
    MaintenanceSchedule,
    MaintenanceTaskKind,
    ScheduleStanding,
    build_schedule,
    calibration_report,
    schedule_standing,
    validate_completion,
)
from veinline.repository import Repository


class MaintenanceStore(Repository):
    """Schedules, breakdowns, spare parts, and service contracts."""

    def _equipment(self, equipment_id: str) -> Equipment:
        return EquipmentStore(self._store).get_equipment(equipment_id)

    def plan_schedule(self, schedule_id: str, equipment_id: str,
                      task: MaintenanceTaskKind, last_done_on: date, *, actor: str,
                      notes: str = "") -> MaintenanceSchedule:
        """Plan a recurring task on the asset's exact class interval."""
        with self._write(actor) as planner:
            equipment = self._equipment(equipment_id)
            schedule = build_schedule(schedule_id, equipment, task, last_done_on,
                                      actor=planner, notes=notes)
            self._require_new("maintenance_schedules", schedule.schedule_id,
                              "duplicate_schedule")
            if self._exists("SELECT 1 FROM maintenance_schedules"
                            " WHERE equipment_id = ? AND task_kind = ?",
                            (equipment_id, task.value)):
                block(f"{equipment_id} already has a {task.value} schedule",
                      "duplicate_schedule_task")
            self._insert("maintenance_schedules", schedule)
            self._audit_event(planner, "maintenance.schedule_planned", schedule.schedule_id,
                              f"{task.value} for {equipment_id} every"
                              f" {schedule.interval_days} days; next due"
                              f" {schedule.next_due_on.isoformat()}")
        return schedule

    def get_schedule(self, schedule_id: str) -> MaintenanceSchedule:
        return self._get("maintenance_schedules", schedule_id, "schedule_not_found",
                         MaintenanceSchedule)

    def list_schedules(self, *, equipment_id: str | None = None,
                       limit: int = 100, offset: int = 0) -> tuple[MaintenanceSchedule, ...]:
        return self._page("maintenance_schedules", {"equipment_id": equipment_id},
                          "next_due_on, schedule_id", MaintenanceSchedule,
                          limit=limit, offset=offset)

    def schedule_report(self, on: date) -> tuple[ScheduleStanding, ...]:
        """Every schedule judged on ``on``, worst (earliest due) first."""
        kinds = {item.equipment_id: item.kind
                 for item in EquipmentStore(self._store).list_equipment(limit=1000)}
        rows = [schedule_standing(schedule, kinds[schedule.equipment_id], on)
                for schedule in self.list_schedules(limit=1000)
                if schedule.equipment_id in kinds]
        return tuple(sorted(rows, key=lambda row: (row.days_until_due,
                                                   row.schedule.schedule_id)))

    def calibration(self, on: date) -> tuple[CalibrationStanding, ...]:
        """Calibration due tracking across the calibrated fleet."""
        return calibration_report(
            EquipmentStore(self._store).list_equipment(limit=1000), on)

    def complete_schedule(self, schedule_id: str, outcome: CheckOutcome,
                          completed_on: date, *, actor: str,
                          notes: str = "") -> MaintenanceCompletion:
        """Record a performed task; pass advances, fail quarantines.

        A pass also moves the register due date (calibration or
        maintenance) and returns the asset to service unless a
        breakdown is still open on it. A fail leaves both due dates
        standing and quarantines the asset, matching ``equipment``.
        """
        with self._write(actor) as performer:
            schedule = self.get_schedule(schedule_id)
            equipment = self._equipment(schedule.equipment_id)
            if equipment.status is EquipmentStatus.RETIRED:
                block(f"equipment {equipment.equipment_id} is retired", "equipment_retired")
            interval = schedule.interval_days
            next_due = (completed_on + timedelta(days=interval)
                        if outcome is CheckOutcome.PASS else schedule.next_due_on)
            completion = validate_completion(MaintenanceCompletion(
                completion_id=self._next_derived_id(
                    "maintenance_completions", "schedule_id", schedule_id, "CMP"),
                schedule_id=schedule_id, equipment_id=equipment.equipment_id,
                task_kind=schedule.task_kind, completed_on=completed_on, outcome=outcome,
                next_due_on=next_due, actor=performer, notes=notes), schedule, equipment.kind)
            self._insert("maintenance_completions", completion)
            if outcome is CheckOutcome.PASS:
                self._update("maintenance_schedules", schedule_id,
                             {"last_done_on": completed_on.isoformat(),
                              "next_due_on": next_due.isoformat(), "actor": performer})
                column = ("calibration_due" if schedule.task_kind
                          is MaintenanceTaskKind.CALIBRATION else "maintenance_due")
                down = self._open_breakdown(equipment.equipment_id)
                status = (EquipmentStatus.MAINTENANCE if down
                          else EquipmentStatus.IN_SERVICE)
                self._update("equipment", equipment.equipment_id,
                             {column: next_due.isoformat(), "status": status.value})
            else:
                self._update("equipment", equipment.equipment_id,
                             {"status": EquipmentStatus.MAINTENANCE.value})
            self._audit_event(performer, f"maintenance.{schedule.task_kind.value}_{outcome.value}",
                              schedule_id,
                              f"{equipment.equipment_id} on {completed_on.isoformat()};"
                              f" next due {next_due.isoformat()}")
        return completion

    def completions_for(self, schedule_id: str) -> tuple[MaintenanceCompletion, ...]:
        self.get_schedule(schedule_id)
        return self._page("maintenance_completions", {"schedule_id": schedule_id},
                          "completed_on, completion_id", MaintenanceCompletion, limit=1000)

    def _open_breakdown(self, equipment_id: str) -> bool:
        return self._exists("SELECT 1 FROM breakdowns WHERE equipment_id = ?"
                            " AND restored_at IS NULL", (equipment_id,))
