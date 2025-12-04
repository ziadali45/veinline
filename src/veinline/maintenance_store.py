"""Persistence for equipment maintenance management.

Every mutation is one audited transaction. Completing a schedule
and moving the asset register's due date are the same write, and an
open breakdown quarantines its asset in the write that ledgers it,
so the register never reads in-service for kit that is down or
past a failed check.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from typing import TypeVar

from veinline import maintenance as mt
from veinline.equipment import CheckOutcome, Equipment, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.failures import block
from veinline.repository import Repository
from veinline.timeutil import format_datetime
from veinline.validation import require_int_range


class MaintenanceStore(Repository):
    """Schedules, breakdowns, spare parts, and service contracts."""

    def _equipment(self, equipment_id: str) -> Equipment:
        return EquipmentStore(self._store).get_equipment(equipment_id)

    def _active_equipment(self, equipment_id: str) -> Equipment:
        equipment = self._equipment(equipment_id)
        if equipment.status is EquipmentStatus.RETIRED:
            block(f"equipment {equipment.equipment_id} is retired", "equipment_retired")
        return equipment

    def plan_schedule(self, schedule_id: str, equipment_id: str,
                      task: mt.MaintenanceTaskKind, last_done_on: date, *, actor: str,
                      notes: str = "") -> mt.MaintenanceSchedule:
        """Plan a recurring task on the asset's exact class interval."""
        with self._write(actor) as planner:
            equipment = self._equipment(equipment_id)
            schedule = mt.build_schedule(schedule_id, equipment, task, last_done_on,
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

    def get_schedule(self, schedule_id: str) -> mt.MaintenanceSchedule:
        return self._get("maintenance_schedules", schedule_id, "schedule_not_found",
                         mt.MaintenanceSchedule)

    def list_schedules(self, *, equipment_id: str | None = None,
                       limit: int = 100, offset: int = 0) -> tuple[mt.MaintenanceSchedule, ...]:
        return self._page("maintenance_schedules", {"equipment_id": equipment_id},
                          "next_due_on, schedule_id", mt.MaintenanceSchedule,
                          limit=limit, offset=offset)

    def schedule_report(self, on: date) -> tuple[mt.ScheduleStanding, ...]:
        """Every schedule judged on ``on``, worst (earliest due) first."""
        kinds = {item.equipment_id: item.kind
                 for item in EquipmentStore(self._store).list_equipment(limit=1000)}
        rows = [mt.schedule_standing(schedule, kinds[schedule.equipment_id], on)
                for schedule in self.list_schedules(limit=1000)
                if schedule.equipment_id in kinds]
        return tuple(sorted(rows, key=lambda row: (row.days_until_due,
                                                   row.schedule.schedule_id)))

    def calibration(self, on: date) -> tuple[mt.CalibrationStanding, ...]:
        """Calibration due tracking across the calibrated fleet."""
        return mt.calibration_report(
            EquipmentStore(self._store).list_equipment(limit=1000), on)

    def complete_schedule(self, schedule_id: str, outcome: CheckOutcome,
                          completed_on: date, *, actor: str,
                          notes: str = "") -> mt.MaintenanceCompletion:
        """Record a performed task; pass advances, fail quarantines.

        A pass also moves the register due date (calibration or
        maintenance) and returns the asset to service unless a
        breakdown is still open on it. A fail leaves both due dates
        standing and quarantines the asset, matching ``equipment``.
        """
        with self._write(actor) as performer:
            schedule = self.get_schedule(schedule_id)
            equipment = self._active_equipment(schedule.equipment_id)
            interval = schedule.interval_days
            next_due = (completed_on + timedelta(days=interval)
                        if outcome is CheckOutcome.PASS else schedule.next_due_on)
            completion = mt.validate_completion(mt.MaintenanceCompletion(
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
                          is mt.MaintenanceTaskKind.CALIBRATION else "maintenance_due")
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

    def completions_for(self, schedule_id: str) -> tuple[mt.MaintenanceCompletion, ...]:
        self.get_schedule(schedule_id)
        return self._page("maintenance_completions", {"schedule_id": schedule_id},
                          "completed_on, completion_id", mt.MaintenanceCompletion, limit=1000)

    def _open_breakdown(self, equipment_id: str) -> bool:
        return self._exists("SELECT 1 FROM breakdowns WHERE equipment_id = ?"
                            " AND restored_at IS NULL", (equipment_id,))

    def record_breakdown(self, breakdown: mt.Breakdown, *, actor: str) -> mt.Breakdown:
        """Ledger a failure; an open one quarantines its asset at once."""
        with self._write(actor, breakdown.reported_at) as reporter:
            self._active_equipment(breakdown.equipment_id)
            checked = mt.validate_breakdown(_with_actor(breakdown, reporter))
            self._require_new("breakdowns", checked.breakdown_id, "duplicate_breakdown")
            for existing in self.list_breakdowns(equipment_id=checked.equipment_id,
                                                 limit=1000):
                if mt.breakdowns_overlap(checked, existing):
                    block(f"{checked.equipment_id} is already down in"
                          f" {existing.breakdown_id}", "breakdown_overlaps_existing")
            self._insert("breakdowns", checked)
            if checked.is_open:
                self._update("equipment", checked.equipment_id,
                             {"status": EquipmentStatus.MAINTENANCE.value})
            self._audit_event(reporter, "maintenance.breakdown_recorded", checked.breakdown_id,
                              f"{checked.equipment_id} {checked.failure_mode.value}"
                              f" {checked.severity.value} at"
                              f" {format_datetime(checked.reported_at)}")
        return checked

    def get_breakdown(self, breakdown_id: str) -> mt.Breakdown:
        return self._get("breakdowns", breakdown_id, "breakdown_not_found", mt.Breakdown)

    def list_breakdowns(self, *, equipment_id: str | None = None,
                        limit: int = 100, offset: int = 0) -> tuple[mt.Breakdown, ...]:
        return self._page("breakdowns", {"equipment_id": equipment_id},
                          "reported_at, breakdown_id", mt.Breakdown, limit=limit, offset=offset)

    def restore_breakdown(self, breakdown_id: str, restored_at: datetime, *,
                          actor: str, root_cause: str = "",
                          responded_at: datetime | None = None) -> mt.Breakdown:
        """Close a breakdown; the asset returns unless another is open."""
        with self._write(actor, restored_at) as restorer:
            current = self.get_breakdown(breakdown_id)
            if not current.is_open:
                block(f"breakdown {breakdown_id} is already restored",
                      "breakdown_already_restored")
            restored = mt.validate_breakdown(_restored(current, restored_at, root_cause,
                                                    responded_at))
            self._update("breakdowns", breakdown_id, {
                "restored_at": format_datetime(restored_at),
                "responded_at": (format_datetime(restored.responded_at)
                                 if restored.responded_at else None),
                "root_cause": restored.root_cause})
            if not self._open_breakdown(current.equipment_id):
                self._update("equipment", current.equipment_id,
                             {"status": EquipmentStatus.IN_SERVICE.value})
            self._audit_event(restorer, "maintenance.breakdown_restored", breakdown_id,
                              f"{current.equipment_id} down"
                              f" {restored.downtime_minutes(restored_at)} minutes;"
                              f" root cause: {restored.root_cause or 'not recorded'}")
        return restored

    def add_spare_part(self, part: mt.SparePart, *, actor: str) -> mt.SparePart:
        with self._write(actor) as keeper:
            checked = mt.validate_spare_part(_with_actor(part, keeper))
            self._require_new("spare_parts", checked.part_id, "duplicate_spare_part")
            if self._exists("SELECT 1 FROM spare_parts WHERE equipment_kind = ?"
                            " AND part_code = ?",
                            (checked.equipment_kind.value, checked.part_code)):
                block(f"part code {checked.part_code} already held for"
                      f" {checked.equipment_kind.value}", "duplicate_part_code")
            self._insert("spare_parts", checked)
            self._audit_event(keeper, "maintenance.spare_part_added", checked.part_id,
                              f"{checked.part_code} for {checked.equipment_kind.value}:"
                              f" {checked.quantity_on_hand} on hand, reorder at"
                              f" {checked.reorder_level}")
        return checked

    def get_spare_part(self, part_id: str) -> mt.SparePart:
        return self._get("spare_parts", part_id, "spare_part_not_found", mt.SparePart)

    def list_spare_parts(self, *, limit: int = 100,
                         offset: int = 0) -> tuple[mt.SparePart, ...]:
        return self._page("spare_parts", {}, "equipment_kind, part_code, part_id",
                          mt.SparePart, limit=limit, offset=offset)

    def use_spare_part(self, part_id: str, breakdown_id: str, quantity: int, *,
                       actor: str, at: datetime, notes: str = "") -> mt.SparePartUse:
        """Consume stock against a breakdown of the class the part fits."""
        with self._write(actor, at) as fitter:
            part = self.get_spare_part(part_id)
            breakdown = self.get_breakdown(breakdown_id)
            equipment = self._equipment(breakdown.equipment_id)
            if equipment.kind is not part.equipment_kind:
                block(f"part {part.part_code} fits {part.equipment_kind.value}, not"
                      f" {equipment.kind.value}", "part_kind_mismatch")
            use = mt.validate_part_use(mt.SparePartUse(
                use_id=self._next_derived_id("spare_part_uses", "breakdown_id",
                                             breakdown_id, "USE"),
                part_id=part_id, breakdown_id=breakdown_id, quantity=quantity,
                used_at=at, actor=fitter, notes=notes))
            if quantity > part.quantity_on_hand:
                block(f"only {part.quantity_on_hand} of {part.part_code} on hand",
                      "insufficient_spare_parts")
            self._insert("spare_part_uses", use)
            self._update("spare_parts", part_id,
                         {"quantity_on_hand": part.quantity_on_hand - quantity})
            self._audit_event(fitter, "maintenance.spare_part_used", part_id,
                              f"{quantity} x {part.part_code} for {breakdown_id};"
                              f" {part.quantity_on_hand - quantity} left")
        return use

    def add_contract(self, contract: mt.ServiceContract, *, actor: str) -> mt.ServiceContract:
        """Register cover; one asset never carries overlapping contracts."""
        with self._write(actor) as registrar:
            self._active_equipment(contract.equipment_id)
            checked = mt.validate_contract(_with_actor(contract, registrar))
            self._require_new("service_contracts", checked.contract_id, "duplicate_contract")
            for existing in self.list_contracts(equipment_id=checked.equipment_id):
                if checked.starts_on <= existing.ends_on \
                        and existing.starts_on <= checked.ends_on:
                    block(f"{checked.equipment_id} already covered by"
                          f" {existing.contract_id} then", "contract_overlaps_existing")
            self._insert("service_contracts", checked)
            self._audit_event(registrar, "maintenance.contract_added", checked.contract_id,
                              f"{checked.provider} covers {checked.equipment_id}"
                              f" {checked.starts_on.isoformat()} to"
                              f" {checked.ends_on.isoformat()}; response"
                              f" {checked.response_hours}h")
        return checked

    def list_contracts(self, *, equipment_id: str | None = None,
                       limit: int = 100, offset: int = 0) -> tuple[mt.ServiceContract, ...]:
        return self._page("service_contracts", {"equipment_id": equipment_id},
                          "starts_on, contract_id", mt.ServiceContract,
                          limit=limit, offset=offset)

    def contract_report(self, on: date) -> tuple[mt.ContractCompliance, ...]:
        """Every contract judged on ``on`` from breakdowns and visits."""
        breakdowns = self.list_breakdowns(limit=1000)
        rows = []
        for contract in self.list_contracts(limit=1000):
            visits = self._count(
                "SELECT COUNT(*) FROM maintenance_completions WHERE equipment_id = ?"
                " AND task_kind = 'preventive' AND outcome = 'pass'"
                " AND completed_on BETWEEN ? AND ?",
                (contract.equipment_id, contract.starts_on.isoformat(),
                 min(on, contract.ends_on).isoformat()))
            rows.append(mt.contract_compliance(contract, breakdowns, visits, on))
        return tuple(rows)


    def summary(self, on: date, *, window_days: int = 90,
                cost_per_hour_minor: int = 0) -> mt.MaintenanceSummary:
        """Fleet position: overdue work, mt.reliability, stock, contracts.

        The mt.reliability window is the ``window_days`` calendar days
        ending on ``on``; capacity is the active (non-retired) fleet
        over that window. Breakdowns reported before the window are
        excluded from mt.reliability but an old still-open one still
        flags attention through ``open_breakdowns``.
        """
        require_int_range(window_days, "window_days", minimum=1, maximum=3660)
        window_end = datetime.combine(on + timedelta(days=1), time.min, tzinfo=timezone.utc)
        window_start = window_end - timedelta(days=window_days)
        breakdowns = self.list_breakdowns(limit=1000)
        in_window = tuple(item for item in breakdowns
                          if window_start <= item.reported_at < window_end)
        fleet = EquipmentStore(self._store).list_equipment(limit=1000)
        assets = max(1, sum(item.status is not EquipmentStatus.RETIRED for item in fleet))
        return mt.MaintenanceSummary(
            on=on, window_days=window_days, schedules=self.schedule_report(on),
            calibration=self.calibration(on),
            reliability=mt.reliability(in_window, window_start, window_end, assets=assets),
            impact=mt.downtime_impact(in_window, window_start, window_end, assets=assets,
                                   cost_per_hour_minor=cost_per_hour_minor),
            contracts=self.contract_report(on), parts=self.list_spare_parts(limit=1000),
            open_breakdowns=sum(item.is_open for item in breakdowns))

RecordT = TypeVar("RecordT")


def _with_actor(record: RecordT, actor: str) -> RecordT:
    """Stamp the audited actor onto a record the caller built."""
    return replace(record, actor=actor)  # type: ignore[type-var]


def _restored(current: mt.Breakdown, restored_at: datetime, root_cause: str,
              responded_at: datetime | None) -> mt.Breakdown:
    return replace(current, restored_at=restored_at,
                   root_cause=root_cause.strip() or current.root_cause,
                   responded_at=responded_at or current.responded_at)

