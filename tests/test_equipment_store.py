"""Store: equipment register, check quarantine, overdue report."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from conftest import ACTOR, refused
from consumables_helpers import make_equipment
from veinline.equipment import CheckKind, CheckOutcome, EquipmentKind, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.store import Store

AT = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)


@pytest.fixture()
def equipment(store: Store) -> EquipmentStore:
    return EquipmentStore(store)


def test_add_registers_asset_with_audit(equipment: EquipmentStore, store: Store) -> None:
    added = equipment.add_equipment(make_equipment(), actor=ACTOR)
    assert added.status is EquipmentStatus.IN_SERVICE
    assert added.calibration_due == date(2027, 3, 31)
    trail = store.audit_trail("equipment", "EQ-1")
    assert [(row["action"], row["detail"]) for row in trail] == [
        ("equipment.add", "centrifuge CF-8841 at Lab 2")]


def test_add_refuses_retired_duplicate_id_and_serial(equipment: EquipmentStore) -> None:
    equipment.add_equipment(make_equipment(), actor=ACTOR)
    refused("equipment_must_start_active", lambda: equipment.add_equipment(
        make_equipment("EQ-2", serial_number="CF-2", status=EquipmentStatus.RETIRED), actor=ACTOR))
    refused("duplicate_equipment", lambda: equipment.add_equipment(
        make_equipment(serial_number="CF-9999"), actor=ACTOR))
    refused("duplicate_serial_number", lambda: equipment.add_equipment(
        make_equipment("EQ-2"), actor=ACTOR))


def test_list_orders_by_maintenance_due_and_filters(equipment: EquipmentStore) -> None:
    equipment.add_equipment(make_equipment("EQ-2", serial_number="FR-1",
                                           kind=EquipmentKind.FRIDGE, calibration_due=None,
                                           maintenance_due=date(2027, 2, 1)), actor=ACTOR)
    equipment.add_equipment(make_equipment("EQ-1", maintenance_due=date(2027, 1, 15)),
                            actor=ACTOR)
    assert [item.equipment_id for item in equipment.list_equipment()] == ["EQ-1", "EQ-2"]
    fridges = equipment.list_equipment(kind=EquipmentKind.FRIDGE)
    assert [item.equipment_id for item in fridges] == ["EQ-2"]
    assert equipment.list_equipment(status=EquipmentStatus.MAINTENANCE) == ()


def test_passing_calibration_advances_due_date(equipment: EquipmentStore,
                                               store: Store) -> None:
    equipment.add_equipment(make_equipment(), actor=ACTOR)
    check = equipment.record_check("EQ-1", CheckKind.CALIBRATION, CheckOutcome.PASS,
                                   date(2027, 6, 30), actor=ACTOR, at=AT, notes="within spec")
    assert (check.check_id, check.performed_by) == ("CHK-1", ACTOR)
    moved = equipment.get_equipment("EQ-1")
    assert moved.calibration_due == date(2027, 6, 30)
    assert moved.maintenance_due == date(2027, 1, 15)
    trail = store.audit_trail("equipment", "EQ-1")
    assert trail[-1]["action"] == "equipment.calibration"
    assert trail[-1]["detail"].endswith("status in_service: within spec")
    assert [entry.check_id for entry in equipment.checks_for("EQ-1")] == ["CHK-1"]


def test_failed_maintenance_quarantines_until_a_pass(equipment: EquipmentStore) -> None:
    equipment.add_equipment(make_equipment(), actor=ACTOR)
    equipment.record_check("EQ-1", CheckKind.MAINTENANCE, CheckOutcome.FAIL,
                           date(2027, 1, 8), actor=ACTOR, at=AT, notes="bearing noise")
    held = equipment.get_equipment("EQ-1")
    assert held.status is EquipmentStatus.MAINTENANCE
    assert held.maintenance_due == date(2027, 1, 15)
    equipment.record_check("EQ-1", CheckKind.MAINTENANCE, CheckOutcome.PASS,
                           date(2027, 7, 15), actor=ACTOR, at=AT)
    released = equipment.get_equipment("EQ-1")
    assert released.status is EquipmentStatus.IN_SERVICE
    assert released.maintenance_due == date(2027, 7, 15)
    assert len(equipment.checks_for("EQ-1")) == 2


def test_check_refuses_unknown_asset_and_stale_next_due(equipment: EquipmentStore) -> None:
    equipment.add_equipment(make_equipment(), actor=ACTOR)
    refused("equipment_not_found", lambda: equipment.record_check(
        "EQ-404", CheckKind.CALIBRATION, CheckOutcome.PASS, date(2027, 6, 30),
        actor=ACTOR, at=AT))
    refused("next_due_not_after_check", lambda: equipment.record_check(
        "EQ-1", CheckKind.CALIBRATION, CheckOutcome.PASS, date(2026, 12, 24),
        actor=ACTOR, at=AT))
    assert equipment.checks_for("EQ-1") == ()


def test_overdue_report_chases_both_due_dates(equipment: EquipmentStore) -> None:
    equipment.add_equipment(make_equipment(
        "EQ-1", calibration_due=date(2026, 12, 20), maintenance_due=date(2027, 6, 30)),
        actor=ACTOR)
    equipment.add_equipment(make_equipment(
        "EQ-2", serial_number="FR-1", kind=EquipmentKind.FRIDGE, calibration_due=None,
        maintenance_due=date(2026, 12, 1)), actor=ACTOR)
    equipment.add_equipment(make_equipment("EQ-3", serial_number="CF-3"), actor=ACTOR)
    report = equipment.overdue(date(2026, 12, 24))
    assert [(entry.equipment.equipment_id, entry.overdue_kinds, entry.days_overdue)
            for entry in report] == [
        ("EQ-2", (CheckKind.MAINTENANCE,), 23), ("EQ-1", (CheckKind.CALIBRATION,), 4)]
    assert equipment.overdue(date(2026, 11, 30)) == ()
