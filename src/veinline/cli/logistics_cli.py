"""Mobile logistics commands: fleet, plans, crew, kit, departure.

``checklist`` ticks one equipment item (the last tick loads the
vehicle); ``check`` is the read-only readiness question and exits 1
with its payload while anything still blocks departure. Conflicts
such as double-booking exit 1 through the typed error payload, and
unusable input exits 2, as everywhere else.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import logistics as lg
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.logistics_store import LogisticsStore, PlanDetail
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_datetime


def _vehicle_line(vehicle: lg.Vehicle) -> str:
    return (f"{vehicle.vehicle_id}\t{vehicle.status.value}\t{vehicle.capacity_boxes} boxes"
            f"\t{vehicle.capacity_seats} seats"
            f"\t{vehicle.temp_min_celsius}..{vehicle.temp_max_celsius} C")


def _plan_line(detail: PlanDetail) -> str:
    plan = detail.plan
    return (f"{plan.plan_id}\t{plan.status.value}\tsession {plan.session_id}"
            f"\tvehicle {plan.vehicle_id}\texpected {plan.expected_units}"
            f"\t{plan.planned_departure_at.isoformat()}..{plan.planned_return_at.isoformat()}")


def _detail_payload(detail: PlanDetail) -> dict[str, object]:
    verdict = lg.assess_readiness(detail.plan, detail.vehicle, detail.crew, detail.checklist)
    payload = render_values(detail.plan)
    crew_by_role: dict[str, int] = {}
    for member in detail.crew:
        crew_by_role[member.role.value] = crew_by_role.get(member.role.value, 0) + 1
    stops = []
    for stop in detail.stops:
        rendered_stop = render_values(stop)
        elapsed = stop.arrives_at - detail.plan.planned_departure_at
        rendered_stop["minutes_from_departure"] = int(elapsed.total_seconds() // 60)
        stops.append(rendered_stop)
    payload.update(crew=[render_values(member) for member in detail.crew],
        crew_by_role=crew_by_role,
        checklist=[render_values(entry) for entry in detail.checklist], stops=stops,
        boxes_needed=verdict.boxes_needed, outstanding_items=list(verdict.outstanding_items),
        missing_roles=list(verdict.missing_roles), ready=verdict.ready,
        checked_items=verdict.checked_items, total_items=verdict.total_items)
    return payload


def _emit_detail(args: argparse.Namespace, detail: PlanDetail, out: TextIO) -> int:
    cli.emit(args, {"plan": _detail_payload(detail)}, _plan_line(detail), out)
    return 0


def _parse_stops(plan_id: str, texts: list[str]) -> tuple[lg.RouteStop, ...]:
    stops: list[lg.RouteStop] = []
    for sequence, text in enumerate(texts, start=1):
        name, separator, moment = text.rpartition("@")
        if not separator or not name.strip() or not moment.strip():
            reject(f"route stop {text!r} must look like NAME@YYYY-MM-DDTHH:MM", "bad_route_stop")
        stops.append(lg.RouteStop(plan_id, sequence, name.strip(),
                               parse_datetime(moment.strip(), "stop")))
    return tuple(stops)


def register(sub: cli.SubParsers) -> None:
    logistics = sub.add_parser("logistics", help="mobile session vehicles, crew and plans")
    commands = logistics.add_subparsers(dest="logistics_command", required=True)
    vehicle_add = commands.add_parser("vehicle-add", help="register a fleet vehicle")
    vehicle_add.add_argument("--id", required=True, help="unique vehicle identifier")
    vehicle_add.add_argument("--boxes", type=int, required=True, help="transport boxes carried")
    vehicle_add.add_argument("--seats", type=int, required=True, help="crew seats")
    vehicle_add.add_argument("--temp-min", type=float, required=True,
                             help="refrigeration band minimum, Celsius")
    vehicle_add.add_argument("--temp-max", type=float, required=True,
                             help="refrigeration band maximum, Celsius")
    vehicle_add.add_argument("--status", default="available",
                             help="available, maintenance, or retired")
    cli.add_notes_argument(vehicle_add)
    vehicles = commands.add_parser("vehicles", help="list fleet vehicles")
    vehicles.add_argument("--status", default=None, help="available, maintenance, or retired")
    cli.add_page_arguments(vehicles)
    plan_add = commands.add_parser("plan-add", help="plan a vehicle trip to a session")
    plan_add.add_argument("--id", required=True, help="unique plan identifier")
    plan_add.add_argument("--session", required=True, help="collection session identifier")
    plan_add.add_argument("--vehicle", required=True, help="vehicle identifier")
    cli.add_datetime_argument(plan_add, "--departs-at", required=True)
    cli.add_datetime_argument(plan_add, "--returns-at", required=True)
    plan_add.add_argument("--expected-units", type=int, required=True,
                          help="units the session is expected to collect")
    plan_add.add_argument("--item", dest="items", action="append", required=True,
                          help="equipment checklist item; repeat per item")
    plan_add.add_argument("--stop", dest="stops", action="append", required=True,
                          help="route stop as NAME@YYYY-MM-DDTHH:MM; repeat in order")
    cli.add_notes_argument(plan_add)
    plans = commands.add_parser("plans", help="list session plans")
    plans.add_argument("--status", default=None,
                       help="planned, loaded, departed, returned, or cancelled")
    plans.add_argument("--vehicle", default=None)
    plans.add_argument("--session", default=None)
    cli.add_page_arguments(plans)
    plan_verbs = (("assign-crew", "assign a crew actor to a plan"),
                  ("checklist", "tick one equipment item as loaded"),
                  ("check", "readiness to depart; exit 1 while blocked"),
                  ("depart", "send a loaded, crewed plan out"),
                  ("return", "record the vehicle back at depot"),
                  ("cancel", "cancel a planned or loaded plan"))
    for name, help_text in plan_verbs:
        verb = commands.add_parser(name, help=help_text)
        verb.add_argument("plan_id")
        if name == "assign-crew":
            verb.add_argument("crew_actor", help="actor name joining the crew")
            verb.add_argument("--role", required=True, help="lead, driver, or phlebotomist")
        elif name == "checklist":
            verb.add_argument("item", nargs="+", help="checklist item text")
        elif name == "cancel":
            verb.add_argument("--reason", required=True, help="why the plan is cancelled")
        if name not in {"assign-crew", "check"}:
            cli.add_at_argument(verb)


def _run_vehicle(args: argparse.Namespace, logistics: LogisticsStore, command: str, out: TextIO,
                 ) -> int:
    if command == "vehicle-add":
        vehicle = lg.Vehicle(args.id, args.boxes, args.seats, args.temp_min, args.temp_max,
                          lg.VehicleStatus.parse(args.status), notes=args.notes)
        added = logistics.add_vehicle(vehicle, actor=args.actor)
        cli.log.info("logistics.vehicle_added", vehicle_id=added.vehicle_id, actor=args.actor)
        cli.emit_record(args, "vehicle", added, _vehicle_line(added), out)
        return 0
    listed = logistics.list_vehicles(lg.VehicleStatus.parse(args.status) if args.status else None,
        limit=args.limit, offset=args.offset)
    cli.emit_records(args, "vehicles", listed, _vehicle_line, "no vehicles found", out=out)
    return 0


def _run_plan(args: argparse.Namespace, logistics: LogisticsStore, command: str, out: TextIO,
              ) -> int:
    if command == "plan-add":
        plan = lg.SessionPlan(args.id, args.session, args.vehicle,
                           parse_datetime(args.departs_at, "departs-at"),
                           parse_datetime(args.returns_at, "returns-at"),
                           args.expected_units, notes=args.notes)
        detail = logistics.create_plan(plan, tuple(args.items),
                                       _parse_stops(args.id, args.stops), actor=args.actor)
        cli.log.info("logistics.plan_created", plan_id=args.id, actor=args.actor)
        return _emit_detail(args, detail, out)
    if command == "plans":
        details = logistics.list_plans(lg.PlanStatus.parse(args.status) if args.status else None,
            vehicle_id=args.vehicle, session_id=args.session, limit=args.limit, offset=args.offset)
        payloads = [_detail_payload(detail) for detail in details]
        lines = [_plan_line(detail) for detail in details]
        cli.emit(args, {"plans": payloads, "count": len(payloads)},
             "\n".join(lines) or "no plans found", out)
        return 0
    return _run_plan_action(args, logistics, command, out)


def _run_plan_action(args: argparse.Namespace, logistics: LogisticsStore, command: str,
                     out: TextIO) -> int:
    if command == "check":
        verdict = logistics.readiness(args.plan_id)
        blockers = [*verdict.outstanding_items, *verdict.missing_roles]
        if verdict.vehicle_status is not lg.VehicleStatus.AVAILABLE:
            blockers.append(f"vehicle {verdict.vehicle_status.value}")
        progress = f"{verdict.checked_items}/{verdict.total_items} items checked"
        text = (f"{args.plan_id} is ready to depart ({progress})" if verdict.ready
                else f"{args.plan_id} is not ready ({verdict.status.value}, {progress}): "
                     + (", ".join(blockers) or "not loaded"))
        cli.emit(args, {"readiness": render_values(verdict)}, text, out)
        return 0 if verdict.ready else 1
    if command == "assign-crew":
        detail = logistics.assign_crew(args.plan_id, args.crew_actor,
                                       lg.CrewRole.parse(args.role), actor=args.actor)
    elif command == "checklist":
        detail = logistics.check_item(args.plan_id, " ".join(args.item),
                                      actor=args.actor, at=cli.at_moment(args))
    elif command == "depart":
        detail = logistics.depart(args.plan_id, actor=args.actor, at=cli.at_moment(args))
    elif command == "return":
        detail = logistics.return_plan(args.plan_id, actor=args.actor, at=cli.at_moment(args))
    else:
        detail = logistics.cancel_plan(args.plan_id, actor=args.actor, reason=args.reason,
                                       at=cli.at_moment(args))
    return _emit_detail(args, detail, out)


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    logistics = LogisticsStore(store)
    command: str = args.logistics_command
    if command in ("vehicle-add", "vehicles"):
        return _run_vehicle(args, logistics, command, out)
    return _run_plan(args, logistics, command, out)


AREA = cli.DbArea("logistics", register, run)
