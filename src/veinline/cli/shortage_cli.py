"""Blood shortage playbook commands: assess, action, summary.

``assess`` records one stock cell (component/group at a site) with
exact daily use; hysteresis chains from the cell's latest recorded
level. ``action`` records one prescribed playbook action against an
assessment -- hospital-facing kinds are the communication log.
``summary`` is a read: current standing (latest per cell, worst
first), or one assessment with its actions, communications, and
missing playbook steps. All three print the full payload and exit
1 while the level in scope is amber or red; bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import shortage as sh
from veinline.blood import BloodGroup, ComponentType
from veinline.cli import common as cli
from veinline.records import render_values
from veinline.shortage_store import RecordedAction, ShortageStore
from veinline.store import Store


def _alert_exit(cell: sh.CellStanding) -> int:
    """Exit 1 while the cell stands amber or red, else 0."""
    return 1 if cell.level.alerting else 0


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "shortage", "blood shortage playbook: cover, alerts, actions")
    assess = commands.add_parser(
        "assess", help="record a stock cell; exit 1 if amber or red")
    assess.add_argument("--id", required=True, help="unique assessment identifier")
    assess.add_argument("--site", required=True, help="site holding the stock")
    cli.add_component_type_argument(assess, required=True)
    assess.add_argument("--blood-group", required=True, help="for example O- or AB+")
    assess.add_argument("--available", type=int, required=True,
                        help="issuable units now (reserved/quarantined excluded)")
    assess.add_argument("--daily-use", required=True,
                        help="exact units issued per day, for example 25/2")
    cli.add_mutation_arguments(assess)
    action = commands.add_parser(
        "action", help="record a prescribed playbook action; exit 1 if alerting")
    action.add_argument("assessment_id")
    action.add_argument("--id", required=True, help="unique action identifier")
    action.add_argument("--kind", required=True,
                        help="playbook kind, for example donor_appeal")
    action.add_argument("--units", type=int, default=0,
                        help="whole units appealed for, requested, or moved")
    action.add_argument("--hospital", default="",
                        help="hospital named by a communication action")
    action.add_argument("--channel", default="",
                        help="phone, email, portal, or meeting")
    action.add_argument("--acknowledged", action="store_true",
                        help="the hospital acknowledged the communication")
    cli.add_mutation_arguments(action)
    summary = commands.add_parser(
        "summary", help="current standing, or one assessment; exit 1 if alerting")
    summary.add_argument("assessment_id", nargs="?", default=None)
    summary.add_argument("--site", default=None, help="only this site's cells")
    cli.add_component_type_argument(summary)
    summary.add_argument("--blood-group", default=None)
    summary.add_argument("--level", default=None,
                         help="only cells currently at green, amber, or red")
    cli.add_page_arguments(summary)


def _cell_payload(cell: sh.CellStanding) -> dict[str, object]:
    record = cell.record
    bands = sh.thresholds_for(record.component_type)
    guidance = sh.elective_guidance(cell.level)
    return {
        "assessment": render_values(
            record, daily_use=cli.decimal_fraction_payload(record.daily_use)),
        "cover_days": cli.decimal_fraction_payload(cell.cover),
        "cover_ratio": cli.decimal_fraction_payload(cell.cover_ratio),
        "level": cell.level.value, "raw_level": record.raw_level.value,
        "previous_level": record.previous_level or None,
        "direction": cell.direction, "alerting": cell.level.alerting,
        "red_below_days": cli.decimal_fraction_payload(bands.red_below),
        "amber_below_days": cli.decimal_fraction_payload(bands.amber_below),
        "exit_threshold_days": cli.decimal_fraction_payload(
            sh.exit_threshold(record.component_type, cell.level)),
        "units_to_amber": cell.units_to_amber,
        "units_to_green": cell.units_to_green,
        "units_to_exit": cell.units_to_exit,
        "surplus_above_green": cell.surplus_above_green,
        "substitute_groups": [group.value for group in cell.substitutes],
        "universal_donor": cell.universal_donor,
        "units_after_one_day": cli.decimal_fraction_payload(cell.units_after_one_day),
        "elective": {"decision": guidance.decision,
                     "review_above_units": guidance.review_above_units,
                     "guidance": guidance.guidance},
        "playbook": [{"kind": step.kind.value, "owner": step.owner,
                      "cadence_hours": step.cadence_hours,
                      "guidance": step.guidance}
                     for step in sh.playbook_for(cell.level)],
    }


def _cell_text(cell: sh.CellStanding) -> str:
    record = cell.record
    cover = "unbounded" if cell.cover is None else f"{cell.cover} days"
    return (f"{record.assessment_id}\t{record.site_name}"
            f"\t{record.component_type.value} {record.blood_group.value}"
            f"\t{record.available_units} units at {record.daily_use}/day"
            f"\tcover {cover}\t{cell.level.value} ({cell.direction})"
            f"\tunits to green {cell.units_to_green}"
            f"\telective {sh.elective_guidance(cell.level).decision}")


def _assess(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    cell = ShortageStore(store).record_assessment(
        args.id, args.site,
        component_type=ComponentType.parse(args.component_type),
        blood_group=BloodGroup.parse(args.blood_group),
        available_units=args.available,
        daily_use=cli.exact_fraction(args.daily_use, "daily_use"),
        at=cli.at_moment(args), notes=args.notes, actor=args.actor)
    cli.emit(args, _cell_payload(cell), _cell_text(cell), out)
    return _alert_exit(cell)


def _action_payload(recorded: RecordedAction) -> dict[str, object]:
    return {"action": render_values(recorded.action),
            "cell": _cell_payload(recorded.cell),
            "missing_actions": [kind.value for kind in recorded.missing_after]}


def _action(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    action = sh.ShortageAction(
        action_id=args.id, assessment_id=args.assessment_id,
        kind=sh.ActionKind.parse(args.kind), units=args.units,
        hospital_name=args.hospital, channel=args.channel,
        acknowledged=args.acknowledged, recorded_at=at, actor=args.actor,
        notes=args.notes)
    recorded = ShortageStore(store).record_action(action, at=at, actor=args.actor)
    missing = ", ".join(kind.value for kind in recorded.missing_after) or "none"
    text = (f"{args.id}\t{args.kind}\tassessment {args.assessment_id}"
            f"\tlevel {recorded.cell.level.value}\tmissing {missing}")
    if recorded.action.kind.is_communication:
        text += (f"\t{recorded.action.hospital_name} via {recorded.action.channel}"
                 f"\tacknowledged {recorded.action.acknowledged}")
    cli.emit(args, _action_payload(recorded), text, out)
    return 1 if recorded.cell.level.alerting else 0


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    shortage = ShortageStore(store)
    if args.assessment_id:
        cell = shortage.standing_of(args.assessment_id)
        actions = shortage.list_actions(args.assessment_id, **cli.page_kwargs(args))
        communications = [a for a in actions if a.kind.is_communication]
        plan = shortage.transfer_plan_for(args.assessment_id)
        payload = {**_cell_payload(cell),
                   "transfer_plan": {
                       "needed_units": plan.needed_units,
                       "offers": [{"site_name": offer.site_name,
                                   "blood_group": offer.blood_group.value,
                                   "units": offer.units,
                                   "surplus_above_green": offer.surplus_above_green}
                                  for offer in plan.offers],
                       "offered_units": plan.offered_units,
                       "remaining_gap": plan.remaining_gap,
                       "closes_gap": plan.closes_gap,
                       "resulting_level": plan.resulting_level.value},
                   "actions": [render_values(a) for a in actions],
                   "action_count": len(actions),
                   "communications": [render_values(a) for a in communications],
                   "missing_actions": [k.value for k in
                                       shortage.missing_for(args.assessment_id)]}
        lines = [_cell_text(cell)] + [
            f"  {a.action_id}\t{a.kind.value}\tunits {a.units}"
            + (f"\t{a.hospital_name} via {a.channel}"
               f"\tacknowledged {a.acknowledged}" if a.kind.is_communication else "")
            for a in actions]
        cli.emit(args, payload, "\n".join(lines), out)
        return _alert_exit(cell)
    summary = shortage.summary(
        site_name=args.site,
        component_type=cli.parse_or_none(ComponentType, args.component_type),
        blood_group=(BloodGroup.parse(args.blood_group) if args.blood_group else None),
        level=cli.parse_or_none(sh.AlertLevel, args.level),
        **cli.page_kwargs(args))
    payload = {
        "cells": [_cell_payload(cell) for cell in summary.cells],
        "count": len(summary.cells), "total_cells": summary.total_cells,
        "green_cells": summary.green_cells, "amber_cells": summary.amber_cells,
        "red_cells": summary.red_cells,
        "worst_level": summary.worst_level.value if summary.worst_level else None,
        "available_units": summary.available_units,
        "daily_use": cli.decimal_fraction_payload(summary.daily_use),
        "units_to_green": summary.units_to_green,
        "by_component": [
            {"component_type": item.component_type.value, "cells": item.cells,
             "worst_level": item.worst_level.value,
             "available_units": item.available_units,
             "daily_use": cli.decimal_fraction_payload(item.daily_use),
             "units_to_green": item.units_to_green}
            for item in summary.by_component],
        "unacknowledged_communications": summary.unacknowledged_communications,
        "incomplete_cells": summary.incomplete_cells,
    }
    header = (f"cells {summary.total_cells}\tgreen {summary.green_cells}"
              f"\tamber {summary.amber_cells}\tred {summary.red_cells}"
              f"\tunits to green {summary.units_to_green}"
              f"\tunacknowledged {summary.unacknowledged_communications}"
              f"\tincomplete {summary.incomplete_cells}")
    lines = [header, *[_cell_text(cell) for cell in summary.cells]]
    cli.emit(args, payload,
             "\n".join(lines) if summary.cells else "no shortage assessments", out)
    return 1 if summary.alerting else 0


AREA = cli.DbArea("shortage", register, cli.area_run(
    {"assess": _assess, "action": _action, "summary": _summary},
    "shortage_command"))
