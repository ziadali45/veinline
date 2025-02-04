"""Domain: equipment calibration, maintenance, and overdue rules."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from conftest import refused
from consumables_helpers import make_equipment
from veinline.equipment import (
    CheckKind,
    CheckOutcome,
    EquipmentCheck,
    EquipmentKind,
    EquipmentStatus,
    apply_check,
    overdue_report,
    validate_check,
    validate_equipment,
)

ON = date(2026, 12, 24)
PERFORMED = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)


def check(kind: CheckKind = CheckKind.CALIBRATION, outcome: CheckOutcome = CheckOutcome.PASS,
          *, equipment_id: str = "EQ-1", next_due: date = date(2027, 6, 30)) -> EquipmentCheck:
    return EquipmentCheck(check_id="CHK-1", equipment_id=equipment_id, kind=kind,
                          performed_at=PERFORMED, outcome=outcome, next_due=next_due,
                          performed_by="engineer-1")


def test_kind_and_outcome_parse_with_short_field_codes() -> None:
    assert EquipmentKind.parse("analyser") is EquipmentKind.ANALYSER
    assert CheckOutcome.parse("fail") is CheckOutcome.FAIL
    refused("unknown_equipment_kind", lambda: EquipmentKind.parse("microscope"))
    refused("unknown_check_outcome", lambda: CheckOutcome.parse("marginal"))


@pytest.mark.parametrize("kind", [EquipmentKind.CENTRIFUGE, EquipmentKind.ANALYSER])
def test_calibrated_kinds_must_carry_a_due_date(kind: EquipmentKind) -> None:
    refused("calibration_due_required",
            lambda: validate_equipment(make_equipment(kind=kind, calibration_due=None)))


def test_fridge_needs_no_calibration_date_but_needs_a_place() -> None:
    fridge = make_equipment(kind=EquipmentKind.FRIDGE, calibration_due=None, location=" Store ")
    assert validate_equipment(fridge).location == "Store"
    refused("blank_serial_number", lambda: validate_equipment(make_equipment(serial_number=" ")))


def test_due_today_is_not_overdue_and_retired_is_not_chased() -> None:
    due_today = make_equipment(calibration_due=ON, maintenance_due=ON)
    assert due_today.overdue_kinds(ON) == ()
    retired = make_equipment(calibration_due=date(2026, 1, 1), maintenance_due=date(2026, 1, 1),
                             status=EquipmentStatus.RETIRED)
    assert not retired.is_overdue(ON)
    assert retired.days_overdue(ON) == 0


def test_overdue_kinds_and_days_use_the_earliest_late_date() -> None:
    late = make_equipment(calibration_due=date(2026, 12, 20), maintenance_due=date(2026, 12, 10))
    assert late.overdue_kinds(ON) == (CheckKind.CALIBRATION, CheckKind.MAINTENANCE)
    assert late.days_overdue(ON) == 14


def test_passing_calibration_moves_only_its_due_date() -> None:
    moved = apply_check(make_equipment(), check())
    assert moved.calibration_due == date(2027, 6, 30)
    assert moved.maintenance_due == date(2027, 1, 15)
    assert moved.status is EquipmentStatus.IN_SERVICE


def test_failed_check_quarantines_and_keeps_due_dates() -> None:
    failed = apply_check(make_equipment(), check(outcome=CheckOutcome.FAIL))
    assert failed.status is EquipmentStatus.MAINTENANCE
    assert failed.calibration_due == date(2027, 3, 31)


def test_passing_maintenance_releases_quarantined_equipment() -> None:
    held = make_equipment(status=EquipmentStatus.MAINTENANCE)
    released = apply_check(held, check(kind=CheckKind.MAINTENANCE, next_due=date(2027, 12, 24)))
    assert released.status is EquipmentStatus.IN_SERVICE
    assert released.maintenance_due == date(2027, 12, 24)


def test_retired_equipment_and_mismatched_check_are_refused() -> None:
    retired = make_equipment(status=EquipmentStatus.RETIRED)
    refused("equipment_retired", lambda: apply_check(retired, check()))
    refused("check_equipment_mismatch",
            lambda: apply_check(make_equipment(), check(equipment_id="EQ-9")))


def test_check_next_due_must_look_forward() -> None:
    assert validate_check(check()).performed_by == "engineer-1"
    refused("next_due_not_after_check", lambda: validate_check(check(next_due=ON)))
    refused("next_due_not_after_check",
            lambda: validate_check(check(next_due=date(2026, 12, 1))))


def test_overdue_report_is_worst_first_and_skips_current_kit() -> None:
    slight = make_equipment("EQ-2", calibration_due=date(2026, 12, 22),
                            maintenance_due=date(2027, 6, 30))
    severe = make_equipment("EQ-1", calibration_due=date(2026, 11, 24),
                            maintenance_due=date(2027, 6, 30))
    current = make_equipment("EQ-3")
    report = overdue_report((slight, current, severe), ON)
    assert [(entry.equipment.equipment_id, entry.days_overdue) for entry in report] == [
        ("EQ-1", 30), ("EQ-2", 2)]
    assert report[0].overdue_kinds == (CheckKind.CALIBRATION,)
