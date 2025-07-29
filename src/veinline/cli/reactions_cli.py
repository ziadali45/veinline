"""Transfusion reaction workup commands: report, workup, summary.

``report`` records a recipient reaction against a patient reference
and unit, deriving grade and imputability from evidence and pre/post
vitals. ``workup`` shows the full assessment (checklist, deadlines,
TRALI/TACO discrimination for lung reactions) and, with
``--complete-test``, appends one completed checklist test. ``summary``
gives exact rates per 1000 units by type and grade. Report/workup
exit 1 with the full payload when the reaction is severe (grade 3+)
or its workup is incomplete; summary exits 1 when the period holds
either. Unusable input exits 2.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline.cli import common as cli
from veinline.failures import reject
from veinline.reactions import (
    AlternativeCause,
    TransfusionReactionType,
    VitalSigns,
)
from veinline.reactions_store import (
    ReactionRate,
    ReactionReport,
    ReactionsStore,
    WorkupView,
)
from veinline.records import render_values
from veinline.roles import require_permission
from veinline.store import Store
from veinline.timeutil import parse_date, parse_datetime

VITALS_HELP = "temp_tenths,systolic,diastolic,pulse,resp_rate,spo2"


def _vitals(text: str, field: str) -> VitalSigns:
    parts = text.split(",")
    try:
        values = [int(part) for part in parts]
    except ValueError:
        reject(f"{field} must be {VITALS_HELP}", "bad_vitals")
    if len(values) != len(VITALS_HELP.split(",")):
        reject(f"{field} must be {VITALS_HELP}", "bad_vitals")
    return VitalSigns(*values)


def _codes(text: str | None) -> tuple[str, ...]:
    return tuple(part for part in (text or "").split(",") if part.strip())


def _fraction(value: Fraction | None) -> dict[str, object] | None:
    return cli.fraction_payload(value, decimal=True)


def _view_payload(view: WorkupView) -> dict[str, object]:
    reaction = view.reaction
    return {
        "reaction": render_values(reaction),
        "vital_delta": render_values(view.delta),
        "grade": reaction.grade.value, "grade_reasons": list(view.grade.reasons),
        "imputability": reaction.imputability.value,
        "imputability_reasons": list(view.imputability.reasons),
        "timing_compatible": view.imputability.timing_compatible,
        "onset_window_minutes": view.imputability.window_minutes,
        "workup": {"required": list(view.workup.required),
                   "completed": list(view.workup.completed),
                   "missing": list(view.workup.missing),
                   "complete": view.workup.complete,
                   "completion": _fraction(view.workup.completion)},
        "discrimination": render_values(view.discrimination)
        if view.discrimination is not None else None,
        "deadlines": {"notify_by": view.deadlines.notify_by.isoformat(),
                      "report_by": view.deadlines.report_by.isoformat()},
        "severe": reaction.grade.is_severe,
    }


def _view_line(view: WorkupView) -> str:
    reaction = view.reaction
    missing = ",".join(view.workup.missing) or "none"
    return (f"{reaction.reaction_id}\t{reaction.patient_ref}\t{reaction.unit_id}"
            f"\t{reaction.reaction_type.value}\t{reaction.grade.value}"
            f"\t{reaction.imputability.value}\tmissing {missing}")


def _emit_view(args: argparse.Namespace, view: WorkupView, out: TextIO) -> int:
    cli.emit(args, _view_payload(view), _view_line(view), out)
    return 1 if view.reaction.grade.is_severe or not view.workup.complete else 0


def register(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("reactions", help="transfusion reaction workups")
    commands = parser.add_subparsers(dest="reactions_command", required=True)
    report = commands.add_parser("report", help="report a recipient reaction")
    report.add_argument("--id", required=True, help="unique reaction identifier")
    cli.add_patient_argument(report, required=True)
    report.add_argument("--unit", required=True, help="component unit identifier")
    report.add_argument("--transfusion", default=None,
                        help="transfusion record linking patient to unit")
    report.add_argument("--type", required=True,
                        help="febrile, allergic, anaphylaxis, trali, taco,"
                             " haemolytic_acute, haemolytic_delayed, hypotensive, septic")
    cli.add_datetime_argument(report, "--onset-at", required=True)
    cli.add_datetime_argument(report, "--reported-at", required=True)
    report.add_argument("--onset-minutes", type=int, required=True,
                        help="minutes from transfusion start to onset")
    report.add_argument("--symptoms", required=True)
    report.add_argument("--pre-vitals", required=True, help=VITALS_HELP)
    report.add_argument("--post-vitals", required=True, help=VITALS_HELP)
    report.add_argument("--evidence", default=None, help="comma-separated evidence codes")
    report.add_argument("--alternative-cause", default="none",
                        help="none, possible, or definite")
    report.add_argument("--completed-tests", default=None,
                        help="comma-separated checklist tests already done")
    cli.add_notes_argument(report)
    workup = commands.add_parser("workup", help="show or advance one workup")
    workup.add_argument("reaction_id")
    workup.add_argument("--complete-test", default=None,
                        help="record this checklist test as completed")
    workup.add_argument("--result", default="")
    cli.add_at_argument(workup)
    summary = commands.add_parser("summary", help="rates per 1000 units by type/grade")
    summary.add_argument("--from", dest="date_from", required=True)
    summary.add_argument("--to", dest="date_to", required=True)
    summary.add_argument("--units-transfused", type=int, default=None,
                         help="denominator; defaults to transfusion records")


def _report(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    reactions = ReactionsStore(store)
    reaction = reactions.report(ReactionReport(
        args.id, args.patient, args.unit, TransfusionReactionType.parse(args.type),
        parse_datetime(args.onset_at, "onset-at"),
        parse_datetime(args.reported_at, "reported-at"), args.onset_minutes,
        args.symptoms, _vitals(args.pre_vitals, "pre-vitals"),
        _vitals(args.post_vitals, "post-vitals"), evidence=_codes(args.evidence),
        alternative_cause=AlternativeCause.parse(args.alternative_cause),
        transfusion_id=args.transfusion,
        completed_tests=_codes(args.completed_tests), notes=args.notes),
        actor=args.actor)
    cli.log.info("reaction_workup.reported", reaction_id=reaction.reaction_id,
                 actor=args.actor)
    return _emit_view(args, reactions.workup(reaction.reaction_id), out)


def _workup(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    reactions = ReactionsStore(store)
    if args.complete_test:
        # The verb reads by default (see READ_VERBS); recording a test
        # mutates, so it checks the operator role explicitly here.
        require_permission(store, args.actor, "reactions")
        reactions.complete_test(args.reaction_id, args.complete_test,
                                result=args.result, completed_at=cli.at_moment(args),
                                actor=args.actor)
    return _emit_view(args, reactions.workup(args.reaction_id), out)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = ReactionsStore(store).summary(
        parse_date(args.date_from, "from"), parse_date(args.date_to, "to"),
        units_transfused=args.units_transfused)
    def rows(entries: tuple[ReactionRate, ...]) -> list[dict[str, object]]:
        return [{"key": row.key, "count": row.count,
                 "rate_per_1000": _fraction(row.rate_per_1000)} for row in entries]
    payload: dict[str, object] = {
        "from": summary.date_from.isoformat(), "to": summary.date_to.isoformat(),
        "units_transfused": summary.units_transfused, "total": summary.total,
        "overall_rate_per_1000": _fraction(summary.overall_rate_per_1000),
        "by_type": rows(summary.by_type), "by_grade": rows(summary.by_grade),
        "severe_count": summary.severe_count,
        "incomplete_count": summary.incomplete_count}
    rate = summary.overall_rate_per_1000
    text = (f"reactions {summary.total}\tunits {summary.units_transfused}"
            f"\trate_per_1000 {rate if rate is not None else 'n/a'}"
            f"\tsevere {summary.severe_count}\tincomplete {summary.incomplete_count}")
    cli.emit(args, payload, text, out)
    return 1 if summary.severe_count or summary.incomplete_count else 0


AREA = cli.DbArea("reactions", register, cli.area_run(
    {"report": _report, "workup": _workup, "summary": _summary},
    "reactions_command"))
