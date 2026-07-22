"""Donor centre capacity commands: plan, scenario, summary.

``plan`` records a centre plan (sessions, chairs/beds, turnaround,
staff, demand, exact yield) and ``scenario`` records added sessions,
extended hours, stations, or staff against it; both are audited
mutations. ``summary`` is a read: every plan's standing, or one plan
with its scenarios. All three print the full payload and exit 1 when
effective capacity falls short of demand; bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.capacity import CapacityAssessment, CapacityInputs, ScenarioRecord
from veinline.capacity_store import CapacityStore, PlanAssessment, RecordedScenario
from veinline.cli import common as cli
from veinline.records import render_values
from veinline.store import Store

_fraction = cli.decimal_fraction_payload


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "capacity", "donor centre capacity planning and scenarios")
    plan = commands.add_parser("plan", help="record a centre plan; exit 1 if short")
    plan.add_argument("--id", required=True, help="unique plan identifier")
    plan.add_argument("--centre", required=True, help="donor centre name")
    plan.add_argument("--period-days", type=int, required=True)
    plan.add_argument("--sessions", type=int, required=True,
                      help="sessions in the period")
    plan.add_argument("--session-minutes", type=int, required=True,
                      help="minutes each session opens")
    plan.add_argument("--chairs", type=int, required=True)
    plan.add_argument("--beds", type=int, required=True)
    plan.add_argument("--chair-minutes", type=int, default=35,
                      help="donor occupancy per chair (default 35)")
    plan.add_argument("--bed-minutes", type=int, default=80,
                      help="donor occupancy per bed (default 80)")
    plan.add_argument("--turnaround-minutes", type=int, default=10,
                      help="reset minutes between donors (default 10)")
    plan.add_argument("--nurses", type=int, required=True)
    plan.add_argument("--screeners", type=int, required=True)
    plan.add_argument("--medical-officers", type=int, required=True)
    plan.add_argument("--nurse-minutes", type=int, default=15,
                      help="nurse minutes per donor (default 15)")
    plan.add_argument("--screener-minutes", type=int, default=10)
    plan.add_argument("--medical-officer-minutes", type=int, default=5)
    plan.add_argument("--demand", type=int, required=True,
                      help="donations demanded in the period")
    plan.add_argument("--yield", dest="yield_fraction", default="9/10",
                      help="usable share of donations, exact fraction")
    cli.add_mutation_arguments(plan)
    scenario = commands.add_parser(
        "scenario", help="record added capacity against a plan; exit 1 if still short")
    scenario.add_argument("plan_id")
    scenario.add_argument("--id", required=True, help="unique scenario identifier")
    scenario.add_argument("--extra-sessions", type=int, default=0)
    scenario.add_argument("--extended-minutes", type=int, default=0,
                          help="minutes added to every session")
    scenario.add_argument("--extra-chairs", type=int, default=0)
    scenario.add_argument("--extra-beds", type=int, default=0)
    scenario.add_argument("--extra-nurses", type=int, default=0)
    scenario.add_argument("--extra-screeners", type=int, default=0)
    scenario.add_argument("--extra-medical-officers", type=int, default=0)
    cli.add_mutation_arguments(scenario)
    summary = commands.add_parser(
        "summary", help="plan standings, or one plan with scenarios; exit 1 if short")
    summary.add_argument("plan_id", nargs="?", default=None)
    summary.add_argument("--centre", default=None, help="only this centre's plans")
    cli.add_page_arguments(summary)


def _assessment_payload(result: CapacityAssessment) -> dict[str, object]:
    return {
        "chair_cycle_minutes": result.chair_cycle_minutes,
        "bed_cycle_minutes": result.bed_cycle_minutes,
        "chair_slots_per_session": result.chair_slots_per_session,
        "bed_slots_per_session": result.bed_slots_per_session,
        "chair_capacity": result.chair_capacity, "bed_capacity": result.bed_capacity,
        "station_capacity": result.station_capacity,
        "nurse_capacity": result.nurse_capacity,
        "screener_capacity": result.screener_capacity,
        "medical_officer_capacity": result.medical_officer_capacity,
        "effective_capacity": result.effective_capacity,
        "per_session_capacity": result.per_session_capacity,
        "bottleneck": result.bottleneck, "demand_gap": result.demand_gap,
        "shortfall": result.shortfall, "coverage": _fraction(result.coverage),
        "shortfall_fraction": _fraction(result.shortfall_fraction),
        "expected_usable": _fraction(result.expected_usable),
        "stations_per_nurse": _fraction(result.stations_per_nurse),
        "nurses_per_station": _fraction(result.nurses_per_station),
        "screeners_per_station": _fraction(result.screeners_per_station),
        "medical_officers_per_station": _fraction(result.medical_officers_per_station),
        "chairs_per_nurse": _fraction(result.chairs_per_nurse),
        "beds_per_nurse": _fraction(result.beds_per_nurse),
        "chair_share": _fraction(result.chair_share),
        "required_nurses": result.required_nurses,
        "required_screeners": result.required_screeners,
        "required_medical_officers": result.required_medical_officers,
        "nurse_shortfall": result.nurse_shortfall,
        "screener_shortfall": result.screener_shortfall,
        "medical_officer_shortfall": result.medical_officer_shortfall,
        "idle_chair_minutes": result.idle_chair_minutes,
        "idle_bed_minutes": result.idle_bed_minutes,
    }


def _plan_payload(item: PlanAssessment) -> dict[str, object]:
    inputs = render_values(item.plan.inputs,
                           yield_fraction=_fraction(item.plan.inputs.yield_fraction))
    return {"plan": render_values(item.plan, inputs=inputs),
            "assessment": _assessment_payload(item.assessment)}


def _plan_text(item: PlanAssessment) -> str:
    plan, result = item.plan, item.assessment
    return (f"{plan.plan_id}\t{plan.centre_name}"
            f"\teffective {result.effective_capacity}"
            f"/{plan.inputs.demand_donations} demand\tgap {result.demand_gap}"
            f"\tcoverage {result.coverage}\tbottleneck {result.bottleneck}"
            f"\tusable {result.expected_usable}"
            f"\tstations/nurse {result.stations_per_nurse}")


def _emit_plan(args: argparse.Namespace, item: PlanAssessment, out: TextIO) -> int:
    cli.emit(args, _plan_payload(item), _plan_text(item), out)
    return 1 if item.assessment.shortfall else 0


def _plan(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    inputs = CapacityInputs(
        period_days=args.period_days, sessions=args.sessions,
        session_minutes=args.session_minutes, chairs=args.chairs, beds=args.beds,
        chair_minutes=args.chair_minutes, bed_minutes=args.bed_minutes,
        turnaround_minutes=args.turnaround_minutes, nurses=args.nurses,
        screeners=args.screeners, medical_officers=args.medical_officers,
        nurse_minutes=args.nurse_minutes, screener_minutes=args.screener_minutes,
        medical_officer_minutes=args.medical_officer_minutes,
        demand_donations=args.demand,
        yield_fraction=cli.exact_fraction(args.yield_fraction, "yield_fraction"))
    item = CapacityStore(store).record_plan(
        args.id, args.centre, inputs, at=cli.at_moment(args), notes=args.notes,
        actor=args.actor)
    return _emit_plan(args, item, out)


def _scenario_payload(recorded: RecordedScenario) -> dict[str, object]:
    result = recorded.result
    return {"scenario": render_values(recorded.scenario),
            "base_effective_capacity": result.base.effective_capacity,
            "base_demand_gap": result.base.demand_gap,
            "assessment": _assessment_payload(result.variant),
            "capacity_gain": result.capacity_gain,
            "usable_gain": _fraction(result.usable_gain),
            "closes_gap": result.closes_gap,
            "extra_sessions_needed": result.extra_sessions_needed,
            "extended_minutes_needed": result.extended_minutes_needed}


def _scenario(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    scenario = ScenarioRecord(
        scenario_id=args.id, plan_id=args.plan_id,
        extra_sessions=args.extra_sessions, extended_minutes=args.extended_minutes,
        extra_chairs=args.extra_chairs, extra_beds=args.extra_beds,
        extra_nurses=args.extra_nurses, extra_screeners=args.extra_screeners,
        extra_medical_officers=args.extra_medical_officers, recorded_at=at,
        actor=args.actor, notes=args.notes)
    recorded = CapacityStore(store).record_scenario(scenario, at=at, actor=args.actor)
    result = recorded.result
    verdict = "closes gap" if result.closes_gap else (
        "gap remains" if result.variant.shortfall else "already covered")
    text = (f"{args.id}\tplan {args.plan_id}\tgain {result.capacity_gain}"
            f"\tusable gain {result.usable_gain}"
            f"\teffective {result.variant.effective_capacity}"
            f"\tgap {result.variant.demand_gap}\t{verdict}"
            f"\tbottleneck {result.variant.bottleneck}")
    cli.emit(args, _scenario_payload(recorded), text, out)
    return 1 if result.variant.shortfall else 0


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    capacity = CapacityStore(store)
    if args.plan_id:
        item = capacity.assess_plan(args.plan_id)
        scenarios = capacity.list_scenarios(args.plan_id, **cli.page_kwargs(args))
        payload = {**_plan_payload(item),
                   "scenarios": [_scenario_payload(s) for s in scenarios],
                   "scenario_count": len(scenarios)}
        lines = [_plan_text(item)] + [
            f"  {s.scenario.scenario_id}\tgain {s.result.capacity_gain}"
            f"\tgap {s.result.variant.demand_gap}" for s in scenarios]
        return cli.emit_verdict(args, payload, "\n".join(lines), out,
                                ok=not (item.assessment.shortfall))
    summary = capacity.summary(centre_name=args.centre, **cli.page_kwargs(args))
    payload = {
        "plans": [_plan_payload(item) for item in summary.plans],
        "count": len(summary.plans), "total_demand": summary.total_demand,
        "total_effective": summary.total_effective,
        "total_shortfall": summary.total_shortfall,
        "shortfall_plans": summary.shortfall_plans,
        "expected_usable": _fraction(summary.expected_usable),
        "worst_coverage_plan": summary.worst_coverage_plan,
    }
    header = (f"plans {len(summary.plans)}\tdemand {summary.total_demand}"
              f"\teffective {summary.total_effective}"
              f"\tshortfall {summary.total_shortfall}"
              f" across {summary.shortfall_plans} plan(s)")
    lines = [header, *[_plan_text(item) for item in summary.plans]]
    cli.emit(args, payload, "\n".join(lines) if summary.plans else "no capacity plans",
             out)
    return 1 if summary.shortfall else 0


AREA = cli.DbArea("capacity", register, cli.area_run(
    {"plan": _plan, "scenario": _scenario, "summary": _summary},
    "capacity_command"))
