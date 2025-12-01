"""Equipment maintenance commands.

Schedule, calibration, breakdown, parts, contract, and summary
reports print in full and exit 1 while anything is overdue, down,
short, or in breach, so a scheduled check can alert on the exit
code alone. Mutations exit 0; unusable input is exit 2 and a state
conflict (overlap, insufficient parts) exit 1 via the error codes.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
from typing import TextIO

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_notes_argument,
    area_run,
    command_group,
    decimal_fraction_payload,
    emit,
    log,
    on_date,
)
from veinline.equipment import CheckOutcome
from veinline.maintenance import (
    Breakdown,
    CalibrationStanding,
    ContractCompliance,
    MaintenanceSummary,
    MaintenanceTaskKind,
    ScheduleStanding,
    SparePart,
)
from veinline.maintenance_store import MaintenanceStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date


def _schedule_entry(row: ScheduleStanding) -> dict[str, object]:
    return render_values(row.schedule, equipment_kind=row.equipment_kind.value,
                         state=row.state.value, days_until_due=row.days_until_due,
                         days_overdue=row.days_overdue)


def _schedule_line(row: ScheduleStanding) -> str:
    schedule = row.schedule
    return (f"{schedule.schedule_id}\t{schedule.equipment_id}\t{schedule.task_kind.value}"
            f"\tevery {schedule.interval_days}d\tnext due {schedule.next_due_on.isoformat()}"
            f"\t{row.state.value}")


def _calibration_entry(row: CalibrationStanding) -> dict[str, object]:
    return render_values(row, state=row.state.value)


def _breakdown_entry(item: Breakdown, until: datetime) -> dict[str, object]:
    return render_values(item, is_open=item.is_open,
                         downtime_minutes=item.downtime_minutes(until),
                         response_minutes=item.response_minutes())


def _part_entry(part: SparePart) -> dict[str, object]:
    return render_values(part, stock_state=part.stock_state.value,
                         suggested_order=part.suggested_order,
                         stock_value_minor=part.stock_value_minor)


def _part_line(part: SparePart) -> str:
    return (f"{part.part_id}\t{part.equipment_kind.value}\t{part.part_code}"
            f"\t{part.quantity_on_hand} on hand\treorder at {part.reorder_level}"
            f"\t{part.stock_state.value}\torder {part.suggested_order}")


def _contract_entry(row: ContractCompliance) -> dict[str, object]:
    return {"contract": render_values(row.contract), "state": row.state.value,
            "breakdowns": row.breakdowns, "response_breaches": row.response_breaches,
            "response_compliance": decimal_fraction_payload(row.response_compliance),
            "expected_visits": decimal_fraction_payload(row.expected_visits),
            "completed_visits": row.completed_visits,
            "visit_compliance": decimal_fraction_payload(row.visit_compliance),
            "compliant": row.compliant}


def _reliability_payload(summary: MaintenanceSummary) -> dict[str, object]:
    figures, impact = summary.reliability, summary.impact
    return {"failures": figures.failures, "open_failures": figures.open_failures,
            "downtime_minutes": figures.downtime_minutes,
            "window_minutes": figures.window_minutes,
            "capacity_minutes": figures.capacity_minutes,
            "mtbf_minutes": decimal_fraction_payload(figures.mtbf_minutes),
            "mttr_minutes": decimal_fraction_payload(figures.mttr_minutes),
            "availability": decimal_fraction_payload(figures.availability),
            "downtime_by_severity": impact.by_severity,
            "downtime_by_failure_mode": impact.by_failure_mode,
            "lost_capacity": decimal_fraction_payload(impact.lost_capacity),
            "downtime_cost_minor": decimal_fraction_payload(impact.cost_minor)}


def _window(on: date, days: int) -> tuple[datetime, datetime]:
    end = datetime.combine(on + timedelta(days=1), time.min, tzinfo=timezone.utc)
    return end - timedelta(days=days), end


def _add_window_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default: today)")
    parser.add_argument("--window-days", type=int, default=90)
    parser.add_argument("--cost-per-hour-minor", type=int, default=0,
                        help="downtime cost per hour in minor units")


def _register_schedules(commands: SubParsers) -> None:
    plan = commands.add_parser("plan", help="plan a recurring task on the class interval")
    plan.add_argument("--id", required=True)
    plan.add_argument("--equipment", required=True)
    plan.add_argument("--task", required=True, help="preventive or calibration")
    plan.add_argument("--last-done", required=True, help="last completion, YYYY-MM-DD")
    add_notes_argument(plan)
    complete = commands.add_parser("complete", help="record a performed scheduled task")
    complete.add_argument("schedule_id")
    complete.add_argument("--outcome", required=True, help="pass or fail")
    complete.add_argument("--completed-on", required=True, help="YYYY-MM-DD")
    add_notes_argument(complete)
    schedule = commands.add_parser("schedule", help="schedules judged on a date")
    schedule.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    schedule.add_argument("--equipment", default=None)
    calibration = commands.add_parser("calibration", help="calibration due tracking")
    calibration.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
def _register_breakdowns(commands: SubParsers) -> None:
    record = commands.add_parser("breakdown-record", help="ledger an equipment breakdown")
    record.add_argument("--id", required=True)
    record.add_argument("--equipment", required=True)
    record.add_argument("--failure-mode", required=True,
                        help="mechanical, electrical, refrigeration, sensor, software, power")
    record.add_argument("--severity", required=True, help="minor, major, or critical")
    record.add_argument("--reported-at", required=True, help="ISO datetime")
    record.add_argument("--responded-at", default=None, help="ISO datetime")
    record.add_argument("--restored-at", default=None, help="ISO datetime; omit while open")
    record.add_argument("--root-cause", default="")
    add_notes_argument(record)
    restore = commands.add_parser("breakdown-restore", help="close an open breakdown")
    restore.add_argument("breakdown_id")
    restore.add_argument("--restored-at", required=True, help="ISO datetime")
    restore.add_argument("--responded-at", default=None, help="ISO datetime")
    restore.add_argument("--root-cause", default="")
    breakdown = commands.add_parser("breakdown", help="breakdowns and exact reliability")
    breakdown.add_argument("--equipment", default=None)
    _add_window_arguments(breakdown)
def _register_parts_contracts(commands: SubParsers) -> None:
    part_add = commands.add_parser("part-add", help="hold a spare part for an equipment class")
    part_add.add_argument("--id", required=True)
    part_add.add_argument("--equipment-kind", required=True)
    part_add.add_argument("--part-code", required=True)
    part_add.add_argument("--description", required=True)
    part_add.add_argument("--quantity", type=int, required=True)
    part_add.add_argument("--reorder-level", type=int, required=True)
    part_add.add_argument("--unit-cost-minor", type=int, required=True)
    part_add.add_argument("--lead-time-days", type=int, required=True)
    add_notes_argument(part_add)
    part_use = commands.add_parser("part-use", help="consume a spare part on a breakdown")
    part_use.add_argument("part_id")
    part_use.add_argument("--breakdown", required=True)
    part_use.add_argument("--quantity", type=int, required=True)
    add_notes_argument(part_use)
    add_at_argument(part_use)
    commands.add_parser("parts", help="spare parts against reorder levels")
    contract = commands.add_parser("contract-add", help="register a service contract")
    contract.add_argument("--id", required=True)
    contract.add_argument("--equipment", required=True)
    contract.add_argument("--provider", required=True)
    contract.add_argument("--coverage", required=True,
                          help="parts_only, parts_and_labour, or full")
    contract.add_argument("--starts-on", required=True, help="YYYY-MM-DD")
    contract.add_argument("--ends-on", required=True, help="YYYY-MM-DD")
    contract.add_argument("--response-hours", type=int, required=True)
    contract.add_argument("--visits-per-year", type=int, required=True)
    contract.add_argument("--annual-cost-minor", type=int, required=True)
    add_notes_argument(contract)
    contracts = commands.add_parser("contracts", help="service contract compliance")
    contracts.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    summary = commands.add_parser("summary", help="fleet maintenance position")
    _add_window_arguments(summary)


def register_maintenance(sub: SubParsers) -> None:
    commands = command_group(sub, "maintenance",
                             "schedules, breakdowns, spare parts, service contracts")
    _register_schedules(commands)


def _plan(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    schedule = MaintenanceStore(store).plan_schedule(
        args.id, args.equipment, MaintenanceTaskKind.parse(args.task),
        parse_date(args.last_done, "last-done"), actor=args.actor, notes=args.notes)
    log.info("maintenance.planned", schedule_id=schedule.schedule_id, actor=args.actor)
    return emit(args, {"schedule": render_values(schedule)},
                f"{schedule.schedule_id}\t{schedule.equipment_id}\t{schedule.task_kind.value}"
                f"\tevery {schedule.interval_days}d\tnext due {schedule.next_due_on}", out)


def _complete(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    done = MaintenanceStore(store).complete_schedule(
        args.schedule_id, CheckOutcome.parse(args.outcome),
        parse_date(args.completed_on, "completed-on"), actor=args.actor, notes=args.notes)
    return emit(args, {"completion": render_values(done)},
                f"{done.completion_id}\t{done.schedule_id}\t{done.outcome.value}"
                f"\tnext due {done.next_due_on.isoformat()}", out)


def _schedule(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = on_date(args)
    rows = [row for row in MaintenanceStore(store).schedule_report(on)
            if args.equipment is None or row.schedule.equipment_id == args.equipment]
    overdue = sum(row.state.is_overdue for row in rows)
    payload: dict[str, object] = {"on": on.isoformat(), "count": len(rows),
                                  "overdue_count": overdue,
                                  "schedules": [_schedule_entry(row) for row in rows]}
    emit(args, payload, "\n".join(_schedule_line(row) for row in rows)
         or f"no maintenance schedules on {on.isoformat()}", out)
    return 1 if overdue else 0


def _calibration(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = on_date(args)
    rows = MaintenanceStore(store).calibration(on)
    overdue = sum(row.state.is_overdue for row in rows)
    payload: dict[str, object] = {"on": on.isoformat(), "count": len(rows),
                                  "overdue_count": overdue,
                                  "calibration": [_calibration_entry(row) for row in rows]}
    lines = [f"{row.equipment_id}\t{row.equipment_kind.value}\tdue"
             f" {row.calibration_due.isoformat()}\t{row.state.value}" for row in rows]
    emit(args, payload, "\n".join(lines) or "no calibrated equipment", out)
    return 1 if overdue else 0



_HANDLERS = {"plan": _plan, "complete": _complete, "schedule": _schedule,
             "calibration": _calibration}

AREA = DbArea("maintenance", register_maintenance,
              area_run(_HANDLERS, "maintenance_command"))
