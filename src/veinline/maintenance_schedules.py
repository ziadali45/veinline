"""Recurring maintenance schedules, calibration, and completions.

Preventive and calibration intervals are fixed per equipment
class, so a schedule's next due date is always its last completion
plus the class interval -- never a date somebody typed. A passed
completion re-derives that date; a failed one leaves the chase
standing. Breakdowns, spare parts, and contracts live in
``veinline.maintenance`` and its sibling modules.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from veinline import validation as v
from veinline.equipment import CheckOutcome, Equipment, EquipmentKind, EquipmentStatus
from veinline.failures import block, reject

# Exact recurring intervals in days, by equipment class. Analysers
# drift fastest and are serviced monthly; cold-chain plant is
# serviced half-yearly; calibration exists only for the classes
# whose readings are calibration claims (centrifuge, analyser).
PREVENTIVE_INTERVAL_DAYS = {EquipmentKind.CENTRIFUGE: 90, EquipmentKind.FRIDGE: 180,
                            EquipmentKind.FREEZER: 180, EquipmentKind.ANALYSER: 30,
                            EquipmentKind.OTHER: 365}
CALIBRATION_INTERVAL_DAYS = {EquipmentKind.CENTRIFUGE: 180, EquipmentKind.ANALYSER: 90}
# Warning lead and grace after the due date, also by class: a late
# analyser stops testing sooner than a late fridge stops storing.
DUE_SOON_DAYS = {EquipmentKind.CENTRIFUGE: 14, EquipmentKind.FRIDGE: 21,
                 EquipmentKind.FREEZER: 21, EquipmentKind.ANALYSER: 7,
                 EquipmentKind.OTHER: 30}
GRACE_DAYS = {EquipmentKind.CENTRIFUGE: 7, EquipmentKind.FRIDGE: 14,
              EquipmentKind.FREEZER: 14, EquipmentKind.ANALYSER: 3,
              EquipmentKind.OTHER: 30}


class MaintenanceTaskKind(v.ParseableEnum):
    PREVENTIVE = "preventive"
    CALIBRATION = "calibration"


class ScheduleState(v.ParseableEnum):
    SCHEDULED = "scheduled"
    DUE_SOON = "due_soon"
    DUE_TODAY = "due_today"
    OVERDUE = "overdue"
    OVERDUE_BEYOND_GRACE = "overdue_beyond_grace"

    @property
    def is_overdue(self) -> bool:
        return self in (ScheduleState.OVERDUE, ScheduleState.OVERDUE_BEYOND_GRACE)


def interval_days(kind: EquipmentKind, task: MaintenanceTaskKind) -> int:
    """The exact class interval; calibration refuses uncalibrated kinds."""
    table = (PREVENTIVE_INTERVAL_DAYS if task is MaintenanceTaskKind.PREVENTIVE
             else CALIBRATION_INTERVAL_DAYS)
    if kind not in table:
        reject(f"a {kind.value} carries no calibration schedule",
               "calibration_not_required")
    return table[kind]


def schedule_state(kind: EquipmentKind, due: date, on: date) -> ScheduleState:
    """Standing of a due date: due today is not overdue (register rule)."""
    days_until = (due - on).days
    if days_until < -GRACE_DAYS[kind]:
        return ScheduleState.OVERDUE_BEYOND_GRACE
    if days_until < 0:
        return ScheduleState.OVERDUE
    if days_until == 0:
        return ScheduleState.DUE_TODAY
    return (ScheduleState.DUE_SOON if days_until <= DUE_SOON_DAYS[kind]
            else ScheduleState.SCHEDULED)


@dataclass(frozen=True)
class MaintenanceSchedule:
    """One recurring task for one asset, on its class interval."""

    schedule_id: str
    equipment_id: str
    task_kind: MaintenanceTaskKind
    interval_days: int
    last_done_on: date
    next_due_on: date
    actor: str
    notes: str = ""

    def state(self, kind: EquipmentKind, on: date) -> ScheduleState:
        return schedule_state(kind, self.next_due_on, on)

    def days_overdue(self, on: date) -> int:
        return max(0, (on - self.next_due_on).days)


def build_schedule(schedule_id: str, equipment: Equipment, task: MaintenanceTaskKind,
                   last_done_on: date, *, actor: str, notes: str = "") -> MaintenanceSchedule:
    """Derive a schedule from the asset's class; dates are never typed in."""
    if equipment.status is EquipmentStatus.RETIRED:
        block(f"equipment {equipment.equipment_id} is retired", "equipment_retired")
    interval = interval_days(equipment.kind, task)
    return validate_schedule(MaintenanceSchedule(
        schedule_id=schedule_id, equipment_id=equipment.equipment_id, task_kind=task,
        interval_days=interval, last_done_on=last_done_on,
        next_due_on=last_done_on + timedelta(days=interval), actor=actor, notes=notes),
        equipment.kind)


def validate_schedule(schedule: MaintenanceSchedule,
                      kind: EquipmentKind) -> MaintenanceSchedule:
    """Refuse a schedule off its class interval or with a typed due date."""
    expected = interval_days(kind, schedule.task_kind)
    if schedule.interval_days != expected:
        reject(f"a {kind.value} {schedule.task_kind.value} interval is {expected} days",
               "interval_not_class_standard")
    if schedule.next_due_on != schedule.last_done_on + timedelta(days=expected):
        reject("next_due_on must be last_done_on plus the class interval",
               "next_due_not_derived")
    return v.cleaned_record(schedule, schedule_id=v.require_identifier,
                          equipment_id=v.require_identifier, actor=v.require_text)


@dataclass(frozen=True)
class ScheduleStanding:
    """A schedule judged on a date, with its asset's class beside it."""

    schedule: MaintenanceSchedule
    equipment_kind: EquipmentKind
    state: ScheduleState
    days_until_due: int
    days_overdue: int


def schedule_standing(schedule: MaintenanceSchedule, kind: EquipmentKind,
                      on: date) -> ScheduleStanding:
    return ScheduleStanding(schedule, kind, schedule.state(kind, on),
                            (schedule.next_due_on - on).days, schedule.days_overdue(on))


@dataclass(frozen=True)
class CalibrationStanding:
    """Calibration due tracking for one calibrated asset."""

    equipment_id: str
    equipment_kind: EquipmentKind
    calibration_due: date
    state: ScheduleState
    days_until_due: int
    days_overdue: int


def calibration_report(equipment: tuple[Equipment, ...],
                       on: date) -> tuple[CalibrationStanding, ...]:
    """Calibrated assets worst-first; retired kit is never chased."""
    rows = [CalibrationStanding(item.equipment_id, item.kind, item.calibration_due,
                                 schedule_state(item.kind, item.calibration_due, on),
                                 (item.calibration_due - on).days,
                                 max(0, (on - item.calibration_due).days))
            for item in equipment if item.kind.needs_calibration
            and item.status is not EquipmentStatus.RETIRED
            and item.calibration_due is not None]
    return tuple(sorted(rows, key=lambda row: (row.days_until_due, row.equipment_id)))


def overdue_fraction(states: tuple[ScheduleState, ...]) -> Fraction | None:
    """Exact share overdue, or None when there is nothing to judge."""
    if not states:
        return None
    return Fraction(sum(state.is_overdue for state in states), len(states))


@dataclass(frozen=True)
class MaintenanceCompletion:
    """One performed scheduled task and the due date it left behind."""

    completion_id: str
    schedule_id: str
    equipment_id: str
    task_kind: MaintenanceTaskKind
    completed_on: date
    outcome: CheckOutcome
    next_due_on: date
    actor: str
    notes: str = ""


def validate_completion(completion: MaintenanceCompletion, schedule: MaintenanceSchedule,
                        kind: EquipmentKind) -> MaintenanceCompletion:
    """A pass re-derives the due date; a fail leaves the chase standing."""
    if completion.schedule_id != schedule.schedule_id \
            or completion.equipment_id != schedule.equipment_id \
            or completion.task_kind is not schedule.task_kind:
        reject("the completion does not name this schedule", "completion_schedule_mismatch")
    if completion.completed_on < schedule.last_done_on:
        reject("completed_on cannot be before the last completion",
               "completed_before_last_done")
    expected = (completion.completed_on + timedelta(days=interval_days(kind, completion.task_kind))
                if completion.outcome is CheckOutcome.PASS else schedule.next_due_on)
    if completion.next_due_on != expected:
        reject("next_due_on must follow the outcome and class interval",
               "next_due_not_derived")
    return v.cleaned_record(completion, completion_id=v.require_identifier,
                          schedule_id=v.require_identifier, equipment_id=v.require_identifier,
                          actor=v.require_text)

