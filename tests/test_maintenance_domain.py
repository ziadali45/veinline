"""Domain: class intervals, schedule standing, calibration chase."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from fractions import Fraction

import pytest

from conftest import refused
from consumables_helpers import make_equipment
from maintenance_helpers import ON, make_schedule
from veinline.equipment import EquipmentKind, EquipmentStatus
from veinline.maintenance import (
    MaintenanceTaskKind,
    ScheduleState,
    build_schedule,
    calibration_report,
    interval_days,
    overdue_fraction,
    schedule_standing,
    validate_schedule,
)


@pytest.mark.parametrize(("kind", "preventive", "calibration"), [
    (EquipmentKind.CENTRIFUGE, 90, 180), (EquipmentKind.ANALYSER, 30, 90),
    (EquipmentKind.FRIDGE, 180, None), (EquipmentKind.FREEZER, 180, None),
    (EquipmentKind.OTHER, 365, None)])
def test_exact_class_intervals(kind: EquipmentKind, preventive: int,
                               calibration: int | None) -> None:
    assert interval_days(kind, MaintenanceTaskKind.PREVENTIVE) == preventive
    if calibration is None:
        refused("calibration_not_required",
                lambda: interval_days(kind, MaintenanceTaskKind.CALIBRATION))
    else:
        assert interval_days(kind, MaintenanceTaskKind.CALIBRATION) == calibration


def test_schedule_due_date_is_derived_from_last_completion() -> None:
    schedule = make_schedule()  # analyser preventive: 30 days
    assert schedule.interval_days == 30
    assert schedule.next_due_on == date(2026, 12, 24)
    fridge = make_schedule(kind=EquipmentKind.FRIDGE, last_done_on=date(2026, 7, 1))
    assert fridge.next_due_on == date(2026, 12, 28)


def test_schedule_refuses_retired_asset_and_off_standard_rows() -> None:
    retired = make_equipment(status=EquipmentStatus.RETIRED)
    refused("equipment_retired", lambda: build_schedule(
        "SCH-9", retired, MaintenanceTaskKind.PREVENTIVE, ON, actor="engineer-1"))
    schedule = make_schedule()
    refused("interval_not_class_standard", lambda: validate_schedule(
        replace(schedule, interval_days=31), EquipmentKind.ANALYSER))
    refused("next_due_not_derived", lambda: validate_schedule(
        replace(schedule, next_due_on=date(2026, 12, 25)), EquipmentKind.ANALYSER))
    refused("blank_actor", lambda: validate_schedule(
        replace(schedule, actor=" "), EquipmentKind.ANALYSER))


@pytest.mark.parametrize(("on", "state", "overdue"), [
    (date(2026, 12, 16), ScheduleState.SCHEDULED, 0),
    (date(2026, 12, 17), ScheduleState.DUE_SOON, 0),
    (date(2026, 12, 24), ScheduleState.DUE_TODAY, 0),
    (date(2026, 12, 27), ScheduleState.OVERDUE, 3),
    (date(2026, 12, 28), ScheduleState.OVERDUE_BEYOND_GRACE, 4)])
def test_standing_uses_analyser_lead_and_grace(on: date, state: ScheduleState,
                                               overdue: int) -> None:
    standing = schedule_standing(make_schedule(), EquipmentKind.ANALYSER, on)
    assert standing.state is state
    assert standing.days_overdue == overdue
    assert standing.days_until_due == (date(2026, 12, 24) - on).days
    assert state.is_overdue is (overdue > 0)


def test_calibration_report_chases_only_calibrated_active_assets() -> None:
    rows = calibration_report((
        make_equipment("EQ-2", serial_number="AN-1", kind=EquipmentKind.ANALYSER,
                       calibration_due=date(2026, 12, 20)),
        make_equipment("EQ-1", calibration_due=date(2026, 12, 30)),
        make_equipment("EQ-3", serial_number="FR-1", kind=EquipmentKind.FRIDGE,
                       calibration_due=None),
        make_equipment("EQ-4", serial_number="CF-9", calibration_due=date(2026, 1, 1),
                       status=EquipmentStatus.RETIRED)), ON)
    assert [(row.equipment_id, row.state, row.days_overdue) for row in rows] == [
        ("EQ-2", ScheduleState.OVERDUE_BEYOND_GRACE, 4),
        ("EQ-1", ScheduleState.DUE_SOON, 0)]


def test_overdue_fraction_is_exact_or_none() -> None:
    assert overdue_fraction(()) is None
    states = (ScheduleState.OVERDUE, ScheduleState.SCHEDULED, ScheduleState.DUE_TODAY)
    assert overdue_fraction(states) == Fraction(1, 3)
