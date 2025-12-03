"""Store: schedules, completions, calibration, breakdowns, parts."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from conftest import ACTOR, refused
from consumables_helpers import make_equipment
from maintenance_helpers import AT, ON, make_breakdown, make_contract, make_part
from veinline.equipment import CheckOutcome, EquipmentKind, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.maintenance import MaintenanceTaskKind, ScheduleState, StockState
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


def test_breakdown_open_quarantines_and_restore_releases(maintenance: MaintenanceStore,
                                                         store: Store) -> None:
    open_one = maintenance.record_breakdown(
        make_breakdown(minutes=None, responded_minutes=20, root_cause=""), actor=ACTOR)
    assert open_one.actor == ACTOR and open_one.is_open
    assert EquipmentStore(store).get_equipment("EQ-1").status is EquipmentStatus.MAINTENANCE
    refused("breakdown_overlaps_existing", lambda: maintenance.record_breakdown(
        make_breakdown("BRK-2", reported_at=AT + timedelta(hours=2)), actor=ACTOR))
    refused("duplicate_breakdown", lambda: maintenance.record_breakdown(
        make_breakdown(equipment_id="EQ-2"), actor=ACTOR))
    restored = maintenance.restore_breakdown("BRK-1", AT + timedelta(hours=3),
                                             actor=ACTOR, root_cause="lamp failed")
    assert restored.downtime_minutes(AT) == 180
    assert EquipmentStore(store).get_equipment("EQ-1").status is EquipmentStatus.IN_SERVICE
    refused("breakdown_already_restored", lambda: maintenance.restore_breakdown(
        "BRK-1", AT + timedelta(hours=4), actor=ACTOR, root_cause="again"))
    assert [row.breakdown_id for row in maintenance.list_breakdowns()] == ["BRK-1"]
    assert store.audit_trail("maintenance", "BRK-1")[-1]["action"] == \
        "maintenance.breakdown_restored"


def test_historical_breakdown_does_not_quarantine(maintenance: MaintenanceStore,
                                                  store: Store) -> None:
    maintenance.record_breakdown(make_breakdown(), actor=ACTOR)
    assert EquipmentStore(store).get_equipment("EQ-1").status is EquipmentStatus.IN_SERVICE


def test_spare_part_use_decrements_and_refuses_mismatch(maintenance: MaintenanceStore) -> None:
    maintenance.record_breakdown(make_breakdown(minutes=None, root_cause=""), actor=ACTOR)
    part = maintenance.add_spare_part(make_part(quantity=2), actor=ACTOR)
    assert part.stock_state is StockState.LOW
    refused("duplicate_part_code", lambda: maintenance.add_spare_part(
        make_part("PART-2"), actor=ACTOR))
    refused("duplicate_spare_part", lambda: maintenance.add_spare_part(
        make_part(), actor=ACTOR))
    use = maintenance.use_spare_part("PART-1", "BRK-1", 1, actor=ACTOR, at=AT)
    assert use.use_id == "USE-BRK-1-1"
    assert maintenance.get_spare_part("PART-1").quantity_on_hand == 1
    refused("insufficient_spare_parts", lambda: maintenance.use_spare_part(
        "PART-1", "BRK-1", 2, actor=ACTOR, at=AT))
    maintenance.record_breakdown(
        make_breakdown("BRK-9", equipment_id="EQ-2", minutes=None, root_cause=""), actor=ACTOR)
    refused("part_kind_mismatch", lambda: maintenance.use_spare_part(
        "PART-1", "BRK-9", 1, actor=ACTOR, at=AT))
    assert [row.part_id for row in maintenance.list_spare_parts()] == ["PART-1"]


def test_contract_overlap_refused_and_report_judges(maintenance: MaintenanceStore) -> None:
    maintenance.plan_schedule("SCH-1", "EQ-1", MaintenanceTaskKind.PREVENTIVE,
                              date(2026, 11, 24), actor=ACTOR)
    maintenance.complete_schedule("SCH-1", CheckOutcome.PASS, ON, actor=ACTOR)
    maintenance.record_breakdown(make_breakdown(responded_minutes=60), actor=ACTOR)
    contract = maintenance.add_contract(make_contract(), actor=ACTOR)
    assert contract.provider == "Acme Medical"
    refused("contract_overlaps_existing", lambda: maintenance.add_contract(
        make_contract("CON-2"), actor=ACTOR))
    refused("duplicate_contract", lambda: maintenance.add_contract(
        make_contract(equipment_id="EQ-2"), actor=ACTOR))
    rows = maintenance.contract_report(ON)
    assert len(rows) == 1
    assert rows[0].breakdowns == 1 and rows[0].response_breaches == 0
    assert rows[0].completed_visits == 1
    assert not rows[0].compliant  # 1 visit against ~3.92 expected
    assert maintenance.list_contracts(equipment_id="EQ-1") == (contract,)


def test_summary_aggregates_attention(maintenance: MaintenanceStore) -> None:
    maintenance.plan_schedule("SCH-1", "EQ-1", MaintenanceTaskKind.PREVENTIVE,
                              date(2026, 11, 20), actor=ACTOR)
    maintenance.record_breakdown(make_breakdown(minutes=90), actor=ACTOR)
    maintenance.add_spare_part(make_part(quantity=0), actor=ACTOR)
    summary = maintenance.summary(ON, window_days=30, cost_per_hour_minor=6000)
    assert summary.overdue_schedules == 1 and summary.overdue_calibrations == 0
    assert summary.open_breakdowns == 0 and len(summary.low_parts) == 1
    assert summary.needs_attention
    assert summary.reliability.failures == 1
    assert summary.impact.cost_minor == 9000
    refused("window_days_out_of_range", lambda: maintenance.summary(ON, window_days=0))


def test_summary_clean_fleet_needs_no_attention(maintenance: MaintenanceStore) -> None:
    summary = maintenance.summary(ON)
    assert not summary.needs_attention
    assert summary.reliability.availability == 1


def test_retired_asset_refused_everywhere(maintenance: MaintenanceStore, store: Store) -> None:
    store.execute("UPDATE equipment SET status = 'retired' WHERE equipment_id = 'EQ-1'")
    refused("equipment_retired", lambda: maintenance.plan_schedule(
        "SCH-1", "EQ-1", MaintenanceTaskKind.PREVENTIVE, ON, actor=ACTOR))
    refused("equipment_retired", lambda: maintenance.record_breakdown(
        make_breakdown(), actor=ACTOR))
    refused("equipment_retired", lambda: maintenance.add_contract(make_contract(), actor=ACTOR))
    store.execute("UPDATE equipment SET status = 'in_service' WHERE equipment_id = 'EQ-1'")
    maintenance.plan_schedule("SCH-1", "EQ-1", MaintenanceTaskKind.PREVENTIVE,
                              date(2026, 11, 24), actor=ACTOR)
    store.execute("UPDATE equipment SET status = 'retired' WHERE equipment_id = 'EQ-1'")
    refused("equipment_retired", lambda: maintenance.complete_schedule(
        "SCH-1", CheckOutcome.PASS, ON, actor=ACTOR))
    assert maintenance.calibration(ON) == ()
    assert maintenance.schedule_report(ON)[0].schedule.schedule_id == "SCH-1"


def test_complete_pass_while_down_stays_in_maintenance(maintenance: MaintenanceStore,
                                                       store: Store) -> None:
    maintenance.plan_schedule("SCH-1", "EQ-1", MaintenanceTaskKind.PREVENTIVE,
                              date(2026, 11, 24), actor=ACTOR)
    maintenance.record_breakdown(make_breakdown(minutes=None, root_cause=""), actor=ACTOR)
    maintenance.complete_schedule("SCH-1", CheckOutcome.PASS, ON, actor=ACTOR)
    equipment = EquipmentStore(store).get_equipment("EQ-1")
    assert equipment.status is EquipmentStatus.MAINTENANCE
    assert equipment.maintenance_due == date(2027, 1, 23)
    summary = maintenance.summary(ON, window_days=1)
    assert summary.open_breakdowns == 1 and summary.needs_attention
    later = maintenance.summary(date(2027, 6, 1), window_days=1)
    assert later.reliability.failures == 0 and later.open_breakdowns == 1
    assert later.needs_attention
