"""Distribution route commands: plan, optimise, summary.

``plan`` records the planner's own point order evaluated exactly
(grid-Manhattan metres, Fraction minutes, minor-unit cost), exiting
1 with the full payload when capacity, a window, a cold-chain leg,
or the shift makes it infeasible. ``optimise`` records a new linked
plan sequenced by nearest-neighbour plus 2-opt. ``summary`` totals
recorded plans and optimisation savings, exiting 1 while any plan
in scope is infeasible. Malformed input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import routes_store as store_module
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.records import render_values
from veinline.routes import DeliveryPoint, GridPoint, RouteRequest, RouteVehicle
from veinline.store import Store
from veinline.timeutil import parse_datetime

_exact_fraction = cli.decimal_exact_fraction_payload
POINT_SPEC_HELP = "id:x_metres:y_metres:demand:window_start:window_end:service_minutes"
POINT_SPEC_FIELDS = 7


def parse_point_spec(spec: str) -> DeliveryPoint:
    """One ``--point`` flag: seven colon fields, all whole numbers."""
    parts = spec.split(":")
    if len(parts) != POINT_SPEC_FIELDS:
        reject(f"point {spec!r} must spell {POINT_SPEC_HELP}", "bad_point_spec")
    try:
        numbers = [int(part) for part in parts[1:]]
    except ValueError:
        reject(f"point {spec!r} has a non-numeric field; {POINT_SPEC_HELP}",
               "bad_point_spec")
    return DeliveryPoint(parts[0], GridPoint(numbers[0], numbers[1]), numbers[2],
                         numbers[3], numbers[4], numbers[5])


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "routes", "distribution route optimisation")
    plan = commands.add_parser("plan", help="record a route plan; exit 1 if infeasible")
    plan.add_argument("--id", required=True, help="unique route plan identifier")
    plan.add_argument("--vehicle-id", required=True)
    plan.add_argument("--capacity-units", type=int, required=True)
    plan.add_argument("--depot-x-metres", type=int, default=0)
    plan.add_argument("--depot-y-metres", type=int, default=0)
    plan.add_argument("--speed-metres-per-minute", type=int, default=500)
    plan.add_argument("--cold-chain-leg-minutes", type=int, default=60)
    plan.add_argument("--shift-minutes", type=int, default=480)
    plan.add_argument("--fixed-cost-minor", type=int, default=0)
    plan.add_argument("--cost-per-km-minor", type=int, default=0)
    plan.add_argument("--point", action="append", required=True, help=POINT_SPEC_HELP)
    cli.add_datetime_argument(plan, "--depart-at")
    cli.add_mutation_arguments(plan)
    optimise = commands.add_parser(
        "optimise", help="nearest-neighbour + 2-opt a plan; exit 1 if infeasible")
    optimise.add_argument("source_plan_id")
    optimise.add_argument("--id", required=True, help="unique new plan identifier")
    cli.add_datetime_argument(optimise, "--depart-at")
    cli.add_mutation_arguments(optimise)
    summary = commands.add_parser(
        "summary", help="route totals and savings; exit 1 if any infeasible")
    summary.add_argument("--plan-id", default=None, help="scope to one plan")


def _plan_payload(assessment: store_module.RoutePlanAssessment) -> dict[str, object]:
    record = assessment.record
    return {
        "plan": render_values(
            record, total_travel_minutes=_exact_fraction(record.total_travel_minutes),
            total_wait_minutes=_exact_fraction(record.total_wait_minutes),
            duration_minutes=_exact_fraction(record.duration_minutes),
            cost_exact_minor=_exact_fraction(record.cost_exact_minor),
            capacity_utilisation=_exact_fraction(
                assessment.evaluation.capacity_utilisation),
            max_leg_travel_minutes=_exact_fraction(
                assessment.evaluation.max_leg_travel_minutes),
            sequence=list(assessment.evaluation.sequence_ids)),
        "stops": [render_values(
            stop, leg_travel_minutes=_exact_fraction(stop.leg_travel_minutes),
            arrival_minutes=_exact_fraction(stop.arrival_minutes),
            wait_minutes=_exact_fraction(stop.wait_minutes),
            departure_minutes=_exact_fraction(stop.departure_minutes),
            cold_chain_remaining_minutes=_exact_fraction(
                stop.cold_chain_remaining_minutes))
            for stop in assessment.stops],
    }


def _plan_text(assessment: store_module.RoutePlanAssessment) -> str:
    plan_record = assessment.record
    verdict = "feasible" if plan_record.feasible else (
        "infeasible " + ",".join(plan_record.reason_codes))
    sequence = ">".join(assessment.evaluation.sequence_ids)
    return (f"{plan_record.plan_id}\t{plan_record.method.value}"
            f"\t{plan_record.vehicle_id}\t{sequence}"
            f"\t{plan_record.total_distance_metres}m"
            f"\tduration {plan_record.duration_minutes}min"
            f"\tload {plan_record.load_units}/{plan_record.capacity_units}"
            f"\tcost {plan_record.cost_minor} minor\t{verdict}")


def _plan(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    vehicle = RouteVehicle(
        vehicle_id=args.vehicle_id, capacity_units=args.capacity_units,
        speed_metres_per_minute=args.speed_metres_per_minute,
        cold_chain_leg_minutes=args.cold_chain_leg_minutes,
        shift_minutes=args.shift_minutes, fixed_cost_minor=args.fixed_cost_minor,
        cost_per_km_minor=args.cost_per_km_minor)
    request = RouteRequest(
        GridPoint(args.depot_x_metres, args.depot_y_metres), vehicle,
        tuple(parse_point_spec(spec) for spec in args.point))
    depart_at = parse_datetime(args.depart_at, "depart_at") if args.depart_at else at
    assessment = store_module.RoutesStore(store).record_plan(
        args.id, request, depart_at=depart_at, at=at, notes=args.notes, actor=args.actor)
    cli.emit(args, _plan_payload(assessment), _plan_text(assessment), out)
    return 0 if assessment.record.feasible else 1


def _optimise(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    depart_at = parse_datetime(args.depart_at, "depart_at") if args.depart_at else None
    result = store_module.RoutesStore(store).optimise_plan(
        args.source_plan_id, args.id, at=cli.at_moment(args), depart_at=depart_at,
        notes=args.notes, actor=args.actor)
    optimisation = result.optimisation
    payload = _plan_payload(result.assessment)
    payload["comparison"] = {
        "source_plan_id": result.source.plan_id,
        "input_distance_metres": optimisation.input_evaluation.total_distance_metres,
        "nearest_distance_metres":
            optimisation.nearest_evaluation.total_distance_metres,
        "optimised_distance_metres":
            optimisation.optimised_evaluation.total_distance_metres,
        "nearest_sequence": list(optimisation.nearest_evaluation.sequence_ids),
        "two_opt_moves": optimisation.two_opt_moves,
        "distance_saved_vs_input_metres":
            optimisation.distance_saved_vs_input_metres,
        "distance_saved_vs_nearest_metres":
            optimisation.distance_saved_vs_nearest_metres,
        "cost_saved_vs_input_minor": optimisation.cost_saved_vs_input_minor,
    }
    text = (_plan_text(result.assessment)
            + f"\tsaved {optimisation.distance_saved_vs_input_metres}m"
              f" vs {result.source.plan_id}")
    cli.emit(args, payload, text, out)
    return 0 if result.assessment.record.feasible else 1


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = store_module.RoutesStore(store).summary(args.plan_id)
    text = (f"plans {summary.plan_count}\tfeasible {summary.feasible_count}"
            f"\tinfeasible {summary.infeasible_count}"
            f"\toptimised {summary.optimised_count}"
            f"\tdistance {summary.total_distance_metres}m"
            f"\tcost {summary.total_cost_minor} minor"
            f"\tsaved {summary.distance_saved_metres}m"
            f"/{summary.cost_saved_minor} minor")
    if summary.infeasible_plan_ids:
        text += "\tinfeasible_plans " + ",".join(summary.infeasible_plan_ids)
    cli.emit(args, {"summary": render_values(summary)}, text, out)
    return 1 if summary.infeasible_count else 0


AREA = cli.DbArea("routes", register, cli.area_run(
    {"plan": _plan, "optimise": _optimise, "summary": _summary}, "routes_command"))
