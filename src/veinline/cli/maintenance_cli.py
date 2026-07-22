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

from veinline import maintenance as mt
from veinline.cli import common as cli
from veinline.equipment import CheckOutcome, EquipmentKind
from veinline.maintenance_store import MaintenanceStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_datetime, parse_datetime_or_none


def _schedule_entry(row: mt.ScheduleStanding) -> dict[str, object]:
    return render_values(row.schedule, equipment_kind=row.equipment_kind.value,
                         state=row.state.value, days_until_due=row.days_until_due,
                         days_overdue=row.days_overdue)


def _schedule_line(row: mt.ScheduleStanding) -> str:
    schedule = row.schedule
    return (f"{schedule.schedule_id}\t{schedule.equipment_id}\t{schedule.task_kind.value}"
            f"\tevery {schedule.interval_days}d\tnext due {schedule.next_due_on.isoformat()}"
            f"\t{row.state.value}")


def _calibration_entry(row: mt.CalibrationStanding) -> dict[str, object]:
    return render_values(row, state=row.state.value)


def _breakdown_entry(item: mt.Breakdown, until: datetime) -> dict[str, object]:
    return render_values(item, is_open=item.is_open,
                         downtime_minutes=item.downtime_minutes(until),
                         response_minutes=item.response_minutes())


def _part_entry(part: mt.SparePart) -> dict[str, object]:
    return render_values(part, stock_state=part.stock_state.value,
                         suggested_order=part.suggested_order,
                         stock_value_minor=part.stock_value_minor)


def _part_line(part: mt.SparePart) -> str:
    return (f"{part.part_id}\t{part.equipment_kind.value}\t{part.part_code}"
            f"\t{part.quantity_on_hand} on hand\treorder at {part.reorder_level}"
            f"\t{part.stock_state.value}\torder {part.suggested_order}")


def _contract_entry(row: mt.ContractCompliance) -> dict[str, object]:
    return {"contract": render_values(row.contract), "state": row.state.value,
            "breakdowns": row.breakdowns, "response_breaches": row.response_breaches,
            "response_compliance": cli.decimal_fraction_payload(row.response_compliance),
            "expected_visits": cli.decimal_fraction_payload(row.expected_visits),
            "completed_visits": row.completed_visits,
            "visit_compliance": cli.decimal_fraction_payload(row.visit_compliance),
            "compliant": row.compliant}


def _reliability_payload(summary: mt.MaintenanceSummary) -> dict[str, object]:
    figures, impact = summary.reliability, summary.impact
    return {"failures": figures.failures, "open_failures": figures.open_failures,
            "downtime_minutes": figures.downtime_minutes,
            "window_minutes": figures.window_minutes,
            "capacity_minutes": figures.capacity_minutes,
            "mtbf_minutes": cli.decimal_fraction_payload(figures.mtbf_minutes),
            "mttr_minutes": cli.decimal_fraction_payload(figures.mttr_minutes),
            "availability": cli.decimal_fraction_payload(figures.availability),
            "downtime_by_severity": impact.by_severity,
            "downtime_by_failure_mode": impact.by_failure_mode,
            "lost_capacity": cli.decimal_fraction_payload(impact.lost_capacity),
            "downtime_cost_minor": cli.decimal_fraction_payload(impact.cost_minor)}


def _window(on: date, days: int) -> tuple[datetime, datetime]:
    end = datetime.combine(on + timedelta(days=1), time.min, tzinfo=timezone.utc)
    return end - timedelta(days=days), end


def _add_on_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default: today)")


def _add_window_arguments(parser: argparse.ArgumentParser) -> None:
    _add_on_argument(parser)
    parser.add_argument("--window-days", type=int, default=90)
    parser.add_argument("--cost-per-hour-minor", type=int, default=0,
                        help="downtime cost per hour in minor units")


def _register_schedules(commands: cli.SubParsers) -> None:
    plan = commands.add_parser("plan", help="plan a recurring task on the class interval")
    plan.add_argument("--id", required=True)
    plan.add_argument("--equipment", required=True)
    plan.add_argument("--task", required=True, help="preventive or calibration")
    plan.add_argument("--last-done", required=True, help="last completion, YYYY-MM-DD")
    cli.add_notes_argument(plan)
    complete = commands.add_parser("complete", help="record a performed scheduled task")
    complete.add_argument("schedule_id")
    complete.add_argument("--outcome", required=True, help="pass or fail")
    complete.add_argument("--completed-on", required=True, help="YYYY-MM-DD")
    cli.add_notes_argument(complete)
    schedule = commands.add_parser("schedule", help="schedules judged on a date")
    _add_on_argument(schedule)
    schedule.add_argument("--equipment", default=None)
    calibration = commands.add_parser("calibration", help="calibration due tracking")
    _add_on_argument(calibration)
def _register_breakdowns(commands: cli.SubParsers) -> None:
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
    cli.add_notes_argument(record)
    restore = commands.add_parser("breakdown-restore", help="close an open breakdown")
    restore.add_argument("breakdown_id")
    restore.add_argument("--restored-at", required=True, help="ISO datetime")
    restore.add_argument("--responded-at", default=None, help="ISO datetime")
    restore.add_argument("--root-cause", default="")
    breakdown = commands.add_parser("breakdown", help="breakdowns and exact reliability")
    breakdown.add_argument("--equipment", default=None)
    _add_window_arguments(breakdown)
def _register_parts_contracts(commands: cli.SubParsers) -> None:
    part_add = commands.add_parser("part-add", help="hold a spare part for an equipment class")
    part_add.add_argument("--id", required=True)
    part_add.add_argument("--equipment-kind", required=True)
    part_add.add_argument("--part-code", required=True)
    part_add.add_argument("--description", required=True)
    part_add.add_argument("--quantity", type=int, required=True)
    part_add.add_argument("--reorder-level", type=int, required=True)
    part_add.add_argument("--unit-cost-minor", type=int, required=True)
    part_add.add_argument("--lead-time-days", type=int, required=True)
    cli.add_notes_argument(part_add)
    part_use = commands.add_parser("part-use", help="consume a spare part on a breakdown")
    part_use.add_argument("part_id")
    part_use.add_argument("--breakdown", required=True)
    part_use.add_argument("--quantity", type=int, required=True)
    cli.add_notes_argument(part_use)
    cli.add_at_argument(part_use)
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
    cli.add_notes_argument(contract)
    contracts = commands.add_parser("contracts", help="service contract compliance")
    _add_on_argument(contracts)
    summary = commands.add_parser("summary", help="fleet maintenance position")
    _add_window_arguments(summary)


def register_maintenance(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "maintenance",
                             "schedules, breakdowns, spare parts, service contracts")
    _register_schedules(commands)
    _register_breakdowns(commands)
    _register_parts_contracts(commands)


def _plan(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    schedule = MaintenanceStore(store).plan_schedule(
        args.id, args.equipment, mt.MaintenanceTaskKind.parse(args.task),
        parse_date(args.last_done, "last-done"), actor=args.actor, notes=args.notes)
    cli.log.info("maintenance.planned", schedule_id=schedule.schedule_id, actor=args.actor)
    return cli.emit(args, {"schedule": render_values(schedule)},
                f"{schedule.schedule_id}\t{schedule.equipment_id}\t{schedule.task_kind.value}"
                f"\tevery {schedule.interval_days}d\tnext due {schedule.next_due_on}", out)


def _complete(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    done = MaintenanceStore(store).complete_schedule(
        args.schedule_id, CheckOutcome.parse(args.outcome),
        parse_date(args.completed_on, "completed-on"), actor=args.actor, notes=args.notes)
    return cli.emit(args, {"completion": render_values(done)},
                f"{done.completion_id}\t{done.schedule_id}\t{done.outcome.value}"
                f"\tnext due {done.next_due_on.isoformat()}", out)


def _emit_overdue(args: argparse.Namespace, on: date, key: str, *,
                  entries: list[dict[str, object]], lines: list[str], empty: str,
                  overdue: int, out: TextIO) -> int:
    payload: dict[str, object] = {"on": on.isoformat(), "count": len(entries),
                                  "overdue_count": overdue, key: entries}
    return cli.emit_verdict(args, payload, "\n".join(lines) or empty, out, ok=not (overdue))


def _schedule(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = cli.on_date(args)
    rows = [row for row in MaintenanceStore(store).schedule_report(on)
            if args.equipment is None or row.schedule.equipment_id == args.equipment]
    return _emit_overdue(args, on, "schedules", entries=[_schedule_entry(row) for row in rows],
                         lines=[_schedule_line(row) for row in rows],
                         empty=f"no maintenance schedules on {on.isoformat()}",
                         overdue=sum(row.state.is_overdue for row in rows), out=out)


def _calibration(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = cli.on_date(args)
    rows = MaintenanceStore(store).calibration(on)
    lines = [f"{row.equipment_id}\t{row.equipment_kind.value}\tdue"
             f" {row.calibration_due.isoformat()}\t{row.state.value}" for row in rows]
    return _emit_overdue(args, on, "calibration",
                         entries=[_calibration_entry(row) for row in rows],
                         lines=lines, empty="no calibrated equipment",
                         overdue=sum(row.state.is_overdue for row in rows), out=out)

def _record_breakdown(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    item = MaintenanceStore(store).record_breakdown(mt.Breakdown(
        breakdown_id=args.id, equipment_id=args.equipment,
        failure_mode=mt.FailureMode.parse(args.failure_mode),
        severity=mt.BreakdownSeverity.parse(args.severity),
        reported_at=parse_datetime(args.reported_at, "reported-at"),
        responded_at=parse_datetime_or_none(args.responded_at, "responded-at"),
        restored_at=parse_datetime_or_none(args.restored_at, "restored-at"),
        root_cause=args.root_cause, actor=args.actor, notes=args.notes), actor=args.actor)
    cli.log.info("maintenance.breakdown", breakdown_id=item.breakdown_id, actor=args.actor)
    state = "open" if item.is_open else "restored"
    entry = _breakdown_entry(item, item.restored_at or item.reported_at)
    return cli.emit(args, {"breakdown": entry},
                f"{item.breakdown_id}\t{item.equipment_id}\t{item.failure_mode.value}"
                f"\t{item.severity.value}\t{state}", out)


def _restore_breakdown(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    restored_at = parse_datetime(args.restored_at, "restored-at")
    item = MaintenanceStore(store).restore_breakdown(
        args.breakdown_id, restored_at, actor=args.actor, root_cause=args.root_cause,
        responded_at=parse_datetime_or_none(args.responded_at, "responded-at"))
    return cli.emit(args, {"breakdown": _breakdown_entry(item, restored_at)},
                f"{item.breakdown_id}\t{item.equipment_id}\trestored"
                f"\tdown {item.downtime_minutes(restored_at)} minutes", out)


def _breakdown(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = cli.on_date(args)
    maintenance = MaintenanceStore(store)
    summary = maintenance.summary(on, window_days=args.window_days,
                                  cost_per_hour_minor=args.cost_per_hour_minor)
    start, end = _window(on, args.window_days)
    rows = [item for item in maintenance.list_breakdowns(equipment_id=args.equipment,
                                                         limit=1000)
            if start <= item.reported_at < end]
    payload: dict[str, object] = {"on": on.isoformat(), "window_days": args.window_days,
                                  "count": len(rows), "open_count": summary.open_breakdowns,
                                  "breakdowns": [_breakdown_entry(item, end) for item in rows],
                                  "reliability": _reliability_payload(summary)}
    lines = [f"{item.breakdown_id}\t{item.equipment_id}\t{item.failure_mode.value}"
             f"\t{item.severity.value}\tdown {item.downtime_minutes(end)} minutes"
             f"\t{'open' if item.is_open else 'restored'}" for item in rows]
    figures = summary.reliability
    lines.append(f"failures {figures.failures}\tdowntime {figures.downtime_minutes} minutes"
                 f"\tavailability {figures.availability}")
    return cli.emit_verdict(args, payload, "\n".join(lines), out, ok=not (summary.open_breakdowns))


def _part_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    part = MaintenanceStore(store).add_spare_part(mt.SparePart(
        part_id=args.id, equipment_kind=EquipmentKind.parse(args.equipment_kind),
        part_code=args.part_code, description=args.description,
        quantity_on_hand=args.quantity, reorder_level=args.reorder_level,
        unit_cost_minor=args.unit_cost_minor, lead_time_days=args.lead_time_days,
        actor=args.actor, notes=args.notes), actor=args.actor)
    return cli.emit(args, {"part": _part_entry(part)}, _part_line(part), out)


def _part_use(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    maintenance = MaintenanceStore(store)
    use = maintenance.use_spare_part(args.part_id, args.breakdown, args.quantity,
                                     actor=args.actor, at=cli.at_moment(args), notes=args.notes)
    part = maintenance.get_spare_part(args.part_id)
    payload: dict[str, object] = {"use": render_values(use), "part": _part_entry(part)}
    return cli.emit(args, payload,
                f"{use.use_id}\t{use.quantity} x {part.part_code} for {use.breakdown_id}"
                f"\t{part.quantity_on_hand} left", out)


def _parts(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    parts = MaintenanceStore(store).list_spare_parts(limit=1000)
    low = [part for part in parts if part.stock_state.value != "ok"]
    payload: dict[str, object] = {"count": len(parts), "low_count": len(low),
                                  "parts": [_part_entry(part) for part in parts]}
    cli.emit(args, payload, "\n".join(_part_line(part) for part in parts)
         or "no spare parts held", out)
    return 1 if low else 0


def _contract_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    contract = MaintenanceStore(store).add_contract(mt.ServiceContract(
        contract_id=args.id, equipment_id=args.equipment, provider=args.provider,
        coverage_level=mt.CoverageLevel.parse(args.coverage),
        starts_on=parse_date(args.starts_on, "starts-on"),
        ends_on=parse_date(args.ends_on, "ends-on"), response_hours=args.response_hours,
        preventive_visits_per_year=args.visits_per_year,
        annual_cost_minor=args.annual_cost_minor, actor=args.actor, notes=args.notes),
        actor=args.actor)
    return cli.emit(args, {"contract": render_values(contract)},
                f"{contract.contract_id}\t{contract.equipment_id}\t{contract.provider}"
                f"\t{contract.starts_on.isoformat()} to {contract.ends_on.isoformat()}", out)


def _contracts(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = cli.on_date(args)
    rows = MaintenanceStore(store).contract_report(on)
    breached = [row for row in rows if not row.compliant
                and row.state.value != "not_started"]
    payload: dict[str, object] = {"on": on.isoformat(), "count": len(rows),
                                  "noncompliant_count": len(breached),
                                  "contracts": [_contract_entry(row) for row in rows]}
    lines = [f"{row.contract.contract_id}\t{row.contract.equipment_id}"
             f"\t{row.contract.provider}\t{row.state.value}"
             f"\t{'compliant' if row.compliant else 'noncompliant'}"
             f"\tbreaches {row.response_breaches}" for row in rows]
    return cli.emit_verdict(args, payload, "\n".join(lines) or "no service contracts", out,
                            ok=not (breached))


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = cli.on_date(args)
    summary = MaintenanceStore(store).summary(
        on, window_days=args.window_days, cost_per_hour_minor=args.cost_per_hour_minor)
    payload: dict[str, object] = {
        "on": on.isoformat(), "window_days": args.window_days,
        "schedules": [_schedule_entry(row) for row in summary.schedules],
        "overdue_schedules": summary.overdue_schedules,
        "calibration": [_calibration_entry(row) for row in summary.calibration],
        "overdue_calibrations": summary.overdue_calibrations,
        "open_breakdowns": summary.open_breakdowns,
        "reliability": _reliability_payload(summary),
        "contracts": [_contract_entry(row) for row in summary.contracts],
        "parts": [_part_entry(part) for part in summary.parts],
        "low_parts": [part.part_id for part in summary.low_parts],
        "needs_attention": summary.needs_attention}
    figures = summary.reliability
    text = (f"on {on.isoformat()}\toverdue schedules {summary.overdue_schedules}"
            f"\toverdue calibrations {summary.overdue_calibrations}"
            f"\topen breakdowns {summary.open_breakdowns}"
            f"\tlow parts {len(summary.low_parts)}"
            f"\tdowntime {figures.downtime_minutes} minutes"
            f"\tavailability {figures.availability}"
            f"\t{'needs attention' if summary.needs_attention else 'ok'}")
    return cli.emit_verdict(args, payload, text, out, ok=not (summary.needs_attention))


_HANDLERS = {"plan": _plan, "complete": _complete, "schedule": _schedule,
             "calibration": _calibration, "breakdown-record": _record_breakdown,
             "breakdown-restore": _restore_breakdown, "breakdown": _breakdown,
             "part-add": _part_add, "part-use": _part_use, "parts": _parts,
             "contract-add": _contract_add, "contracts": _contracts, "summary": _summary}

AREA = cli.DbArea("maintenance", register_maintenance,
              cli.area_run(_HANDLERS, "maintenance_command"))
