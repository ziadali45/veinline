"""Rostering commands: plan, check, summary.

``plan`` records a whole roster — shifts, per-shift competency
requirements, declared availability, assignments — and exits 1 with
the full violation payload when the roster cannot run as planned;
the record stands either way. ``check`` re-judges a stored roster
against the live competency ledger, and ``summary`` reports coverage
and fairness for one roster or all of them. Both exit 1 while any
roster in scope is infeasible. Malformed specs and unusable input
exit 2; unknown roster, staff, or competency identifiers exit 1.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from typing import TextIO

from veinline import rostering
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.records import render_values
from veinline.rostering_store import RosterAssessment, RosteringStore
from veinline.store import Store
from veinline.timeutil import parse_date, parse_datetime

SHIFT_HELP = "shift-id|starts-at|ends-at"
REQUIRE_HELP = "shift-id|competency-id|required-count"
AVAILABLE_HELP = "staff-id|starts-at|ends-at"
ASSIGN_HELP = "shift-id|staff-id|competency-id"


def _parts(spec: str, count: int, help_text: str, code: str) -> list[str]:
    parts = [part.strip() for part in spec.split("|")]
    if len(parts) != count or not all(parts):
        reject(f"spec {spec!r} must spell {help_text}", code)
    return parts


def _window(spec: str, help_text: str, code: str) -> tuple[str, datetime, datetime]:
    first, start, end = _parts(spec, 3, help_text, code)
    return first, parse_datetime(start, "starts_at"), parse_datetime(end, "ends_at")


def parse_shift_spec(roster_id: str, spec: str) -> rostering.RosterShift:
    shift_id, start, end = _window(spec, SHIFT_HELP, "bad_shift_spec")
    return rostering.RosterShift(roster_id, shift_id, start, end)


def parse_requirement_spec(roster_id: str, spec: str) -> rostering.ShiftRequirement:
    shift_id, competency_id, count = _parts(spec, 3, REQUIRE_HELP, "bad_requirement_spec")
    try:
        required = int(count)
    except ValueError:
        reject(f"requirement {spec!r} has a non-numeric count; {REQUIRE_HELP}",
               "bad_requirement_spec")
    return rostering.ShiftRequirement(roster_id, shift_id, competency_id, required)


def parse_availability_spec(roster_id: str, spec: str) -> rostering.StaffAvailability:
    staff_id, start, end = _window(spec, AVAILABLE_HELP, "bad_availability_spec")
    return rostering.StaffAvailability(roster_id, staff_id, start, end)


def parse_assignment_spec(
    roster_id: str, index: int, spec: str,
) -> rostering.RosterAssignment:
    shift_id, staff_id, competency_id = _parts(spec, 3, ASSIGN_HELP, "bad_assignment_spec")
    return rostering.RosterAssignment(roster_id, shift_id, f"{roster_id}-A{index:03d}",
                            staff_id, competency_id)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "rostering", "workforce rostering")
    plan = commands.add_parser("plan", help="record a roster; exit 1 if infeasible")
    plan.add_argument("--id", required=True, help="unique roster identifier")
    plan.add_argument("--name", required=True, help="what this roster covers")
    plan.add_argument("--starts-on", required=True, help="first day, YYYY-MM-DD")
    plan.add_argument("--ends-on", required=True, help="last day, YYYY-MM-DD")
    rule_defaults = rostering.WorkingTimeRules()
    plan.add_argument("--max-weekly-minutes", type=int,
                      default=rule_defaults.max_weekly_minutes)
    plan.add_argument("--min-rest-minutes", type=int, default=rule_defaults.min_rest_minutes)
    plan.add_argument("--max-shift-minutes", type=int, default=rule_defaults.max_shift_minutes)
    plan.add_argument("--max-night-shifts-per-week", type=int,
                      default=rule_defaults.max_night_shifts_per_week)
    plan.add_argument("--max-consecutive-nights", type=int,
                      default=rule_defaults.max_consecutive_nights)
    plan.add_argument("--max-consecutive-days", type=int,
                      default=rule_defaults.max_consecutive_days)
    plan.add_argument("--shift", action="append", required=True, help=SHIFT_HELP)
    plan.add_argument("--require", action="append", required=True, help=REQUIRE_HELP)
    plan.add_argument("--available", action="append", default=[], help=AVAILABLE_HELP)
    plan.add_argument("--assign", action="append", default=[], help=ASSIGN_HELP)
    cli.add_mutation_arguments(plan)
    check = commands.add_parser("check", help="re-judge a roster; exit 1 if infeasible")
    check.add_argument("roster_id")
    summary = commands.add_parser(
        "summary", help="coverage and fairness; exit 1 if any infeasible")
    summary.add_argument("roster_id", nargs="?", default=None,
                         help="scope to one roster (default: all)")


def _assessment_payload(assessment: RosterAssessment) -> dict[str, object]:
    bundle, verdict = assessment.bundle, assessment.evaluation
    fairness = verdict.fairness
    return {
        "roster": render_values(bundle.roster),
        "shifts": [render_values(item) for item in bundle.shifts],
        "requirements": [render_values(item) for item in bundle.requirements],
        "availability": [render_values(item) for item in bundle.availability],
        "assignments": [render_values(item) for item in bundle.assignments],
        "feasible": verdict.feasible,
        "coverage": cli.decimal_fraction_payload(verdict.coverage),
        "required_slots": verdict.required_slots,
        "filled_slots": verdict.filled_slots,
        "assigned_slots": verdict.assigned_slots,
        "violations": [render_values(item) for item in verdict.violations],
        "shift_coverage": [
            render_values(row, coverage=cli.decimal_fraction_payload(row.coverage))
            for row in verdict.shift_coverage],
        "staff_loads": [render_values(load) for load in verdict.staff_loads],
        "fairness": render_values(
            fairness,
            mean_minutes=cli.decimal_fraction_payload(fairness.mean_minutes),
            variance_minutes=cli.decimal_fraction_payload(fairness.variance_minutes),
            mean_night_shifts=cli.decimal_fraction_payload(fairness.mean_night_shifts),
            variance_night_shifts=cli.decimal_fraction_payload(
                fairness.variance_night_shifts)),
    }


def _assessment_text(assessment: RosterAssessment) -> str:
    roster, verdict = assessment.bundle.roster, assessment.evaluation
    state = "feasible" if verdict.feasible else (
        f"infeasible {len(verdict.violations)} violations")
    lines = [f"{roster.roster_id}\t{roster.name}"
             f"\t{roster.starts_on.isoformat()}..{roster.ends_on.isoformat()}"
             f"\tcoverage {verdict.filled_slots}/{verdict.required_slots}"
             f" ({verdict.coverage})\t{state}"]
    lines.extend(f"{item.code}\t{item.message}" for item in verdict.violations)
    lines.extend(f"{load.staff_id}\t{load.minutes} minutes"
                 f"\t{load.shift_count} shifts\t{load.night_shifts} nights"
                 for load in verdict.staff_loads)
    fairness = verdict.fairness
    lines.append(f"fairness\tmean {fairness.mean_minutes} minutes"
                 f"\tvariance {fairness.variance_minutes}"
                 f"\trange {fairness.range_minutes}")
    return "\n".join(lines)


def _emit_assessment(
    args: argparse.Namespace, assessment: RosterAssessment, out: TextIO,
) -> int:
    cli.emit(args, _assessment_payload(assessment), _assessment_text(assessment), out)
    return 0 if assessment.evaluation.feasible else 1


def _plan(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    rules = rostering.WorkingTimeRules(
        max_weekly_minutes=args.max_weekly_minutes,
        min_rest_minutes=args.min_rest_minutes,
        max_shift_minutes=args.max_shift_minutes,
        max_night_shifts_per_week=args.max_night_shifts_per_week,
        max_consecutive_nights=args.max_consecutive_nights,
        max_consecutive_days=args.max_consecutive_days)
    roster = rostering.Roster(args.id, args.name, parse_date(args.starts_on, "starts_on"),
                    parse_date(args.ends_on, "ends_on"), rules, args.actor, at,
                    notes=args.notes)
    bundle = rostering.RosterBundle(
        roster,
        tuple(parse_shift_spec(args.id, spec) for spec in args.shift),
        tuple(parse_requirement_spec(args.id, spec) for spec in args.require),
        tuple(parse_availability_spec(args.id, spec) for spec in args.available),
        tuple(parse_assignment_spec(args.id, index, spec)
              for index, spec in enumerate(args.assign, start=1)))
    assessment = RosteringStore(store).plan_roster(bundle, actor=args.actor, at=at)
    cli.log.info("rostering.planned", roster_id=args.id, actor=args.actor,
                 feasible=assessment.evaluation.feasible)
    return _emit_assessment(args, assessment, out)


def _check(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _emit_assessment(args, RosteringStore(store).check_roster(args.roster_id), out)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    assessments = RosteringStore(store).summary(args.roster_id)
    if args.roster_id is not None:
        return _emit_assessment(args, assessments[0], out)
    payload: dict[str, object] = {
        "rosters": [{
            "roster": render_values(item.bundle.roster),
            "feasible": item.evaluation.feasible,
            "coverage": cli.decimal_fraction_payload(item.evaluation.coverage),
            "required_slots": item.evaluation.required_slots,
            "filled_slots": item.evaluation.filled_slots,
            "violation_count": len(item.evaluation.violations),
            "violations": [render_values(v) for v in item.evaluation.violations],
        } for item in assessments],
        "count": len(assessments),
        "feasible_count": sum(item.evaluation.feasible for item in assessments),
        "infeasible_count": sum(not item.evaluation.feasible for item in assessments),
    }
    text = "\n".join(_assessment_text(item).splitlines()[0] for item in assessments)
    return cli.emit_verdict(args, payload, text or "no rosters recorded", out,
                            ok=not (payload["infeasible_count"]))


AREA = cli.DbArea("rostering", register, cli.area_run(
    {"plan": _plan, "check": _check, "summary": _summary}, "rostering_command"))
