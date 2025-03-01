"""Competency commands: define, staff, train, assess, matrix, chase, check.

``check`` and ``overdue`` print their full payload and exit 1 on a
negative answer (not competent, something to chase), so a rota
script can gate on the exit code alone. ``check`` only reports: it
does not change what any other command allows, and role enforcement
stays exactly as ``veinline.roles`` defines it. Unusable input —
an unknown area, method, or outcome, a malformed date — exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_notes_argument,
    area_run,
    emit,
    emit_record,
    log,
    on_date,
)
from veinline.competency import (
    AssessmentMethod,
    AssessmentOutcome,
    CompetencyArea,
    CompetencyAssessment,
    CompetencyDefinition,
    StaffMember,
    Standing,
    TrainingRecord,
    renewal_due,
)
from veinline.competency_store import CompetencyStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date

_AREAS = "collection, testing, components, inventory, dispatch, or clinical"


def _standing_line(cell: Standing) -> str:
    due = f"\trenewal due {cell.renewal_due.isoformat()}" if cell.renewal_due else ""
    late = f"\t{cell.days_overdue} days overdue" if cell.days_overdue else ""
    return (f"{cell.operator_name}\t{cell.competency_id}\t{cell.area.value}"
            f"\t{cell.status.value}{due}{late}")


def _add_subject_arguments(parser: argparse.ArgumentParser, date_help: str) -> None:
    """Staff, competency, and date flags training and assessment share."""
    parser.add_argument("--staff", required=True, help="staff identifier")
    parser.add_argument("--competency", required=True, help="competency identifier")
    parser.add_argument("--on", required=True, help=date_help)


def _add_report_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default: today)")
    parser.add_argument("--within-days", type=int, default=30,
                        help="renewal warning window in days (default: 30)")


def register(sub: SubParsers) -> None:
    competency = sub.add_parser("competency", help="staff training and competency")
    commands = competency.add_subparsers(dest="competency_command", required=True)
    define = commands.add_parser("define", help="define an assessable competency")
    define.add_argument("--id", required=True, help="unique competency identifier")
    define.add_argument("--title", required=True, help="what the holder can do")
    define.add_argument("--area", required=True, help=_AREAS)
    define.add_argument("--method", required=True,
                        help="observation, examination, simulation, or portfolio")
    define.add_argument("--validity-months", type=int, required=True,
                        help="months a competent assessment stays valid, 1..60")
    staff_add = commands.add_parser("staff-add", help="register a staff member")
    staff_add.add_argument("--id", required=True, help="unique staff identifier")
    staff_add.add_argument("--operator", required=True, help="audit actor name they work under")
    staff_add.add_argument("--name", required=True, help="full name")
    staff_add.add_argument("--job-title", default="", help="role title, e.g. biomedical scientist")
    train = commands.add_parser("train", help="record training toward a competency")
    train.add_argument("--id", required=True, help="unique training identifier")
    _add_subject_arguments(train, "training date, YYYY-MM-DD")
    train.add_argument("--trainer", required=True, help="who delivered the training")
    add_notes_argument(train)
    assess = commands.add_parser("assess", help="record a competency assessment")
    assess.add_argument("--id", required=True, help="unique assessment record identifier")
    _add_subject_arguments(assess, "assessment date, YYYY-MM-DD")
    assess.add_argument("--assessor", required=True, help="who judged (not the person assessed)")
    assess.add_argument("--outcome", required=True, help="competent or not-yet")
    assess.add_argument("--evidence", required=True, help="what the verdict rests on")
    add_notes_argument(assess)
    matrix = commands.add_parser("matrix", help="training matrix summary")
    _add_report_arguments(matrix)
    matrix.add_argument("--area", default=None, help=f"limit to one area: {_AREAS}")
    overdue = commands.add_parser("overdue", help="expired and renewal-due competencies")
    _add_report_arguments(overdue)
    check = commands.add_parser("check", help="may this operator work in an area?")
    check.add_argument("operator_name", help="audit actor name to check")
    check.add_argument("--area", required=True, help=_AREAS)
    check.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default: today)")


def _define(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    definition = CompetencyDefinition(
        args.id, args.title, CompetencyArea.parse(args.area),
        AssessmentMethod.parse(args.method), args.validity_months)
    defined = CompetencyStore(store).define_competency(definition, actor=args.actor)
    log.info("competency.defined", competency_id=defined.competency_id, actor=args.actor)
    emit_record(args, "competency", defined,
                f"{defined.competency_id}\t{defined.area.value}\t{defined.method.value}"
                f"\tvalid {defined.validity_months} months\t{defined.title}", out)
    return 0


def _staff_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    member = StaffMember(args.id, args.operator, args.name, args.job_title)
    added = CompetencyStore(store).add_staff(member, actor=args.actor)
    emit_record(args, "staff_member", added,
                f"{added.staff_id}\t{added.operator_name}\t{added.full_name}"
                + (f"\t{added.job_title}" if added.job_title else ""), out)
    return 0


def _train(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = TrainingRecord(args.id, args.staff, args.competency,
                            parse_date(args.on, "on"), args.trainer, args.notes)
    trained = CompetencyStore(store).record_training(record, actor=args.actor)
    emit_record(args, "training_record", trained,
                f"{trained.training_id}\t{trained.staff_id}\t{trained.competency_id}"
                f"\t{trained.trained_on.isoformat()}\t{trained.trainer}", out)
    return 0


def _record_assessment(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    competency = CompetencyStore(store)
    assessment = CompetencyAssessment(
        args.id, args.staff, args.competency, parse_date(args.on, "on"), args.assessor,
        AssessmentOutcome.parse(args.outcome), args.evidence, args.notes)
    recorded = competency.record_assessment(assessment, actor=args.actor)
    due = (renewal_due(competency.get_definition(recorded.competency_id), recorded)
           if recorded.outcome is AssessmentOutcome.COMPETENT else None)
    payload: dict[str, object] = {
        "assessment": render_values(recorded, renewal_due=due.isoformat() if due else None)}
    text = (f"{recorded.assessment_id}\t{recorded.staff_id}\t{recorded.competency_id}"
            f"\t{recorded.outcome.value}\t{recorded.assessed_on.isoformat()}"
            + (f"\trenewal due {due.isoformat()}" if due else ""))
    emit(args, payload, text, out)
    return 0


def _matrix(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = on_date(args)
    area = CompetencyArea.parse(args.area) if args.area else None
    matrix = CompetencyStore(store).matrix(on, within_days=args.within_days, area=area)
    payload: dict[str, object] = {
        "on": on.isoformat(), "within_days": args.within_days,
        "area": area.value if area else None, "counts": matrix.counts,
        "by_area": matrix.by_area, "rows": [render_values(row) for row in matrix.rows]}
    lines = []
    for row in matrix.rows:
        cells = " ".join(f"{cell.competency_id}:{cell.status.value}" for cell in row.cells)
        lines.append(f"{row.operator_name}\t{row.current_count}/{row.total_count} current"
                     + (f"\t{cells}" if cells else ""))
    summary = ", ".join(f"{name} {count}" for name, count in matrix.counts.items())
    emit(args, payload, "\n".join([*lines, summary]) if lines else "no staff registered", out)
    return 0


def _renewal_chase(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = on_date(args)
    chased = CompetencyStore(store).overdue(on, within_days=args.within_days)
    payload: dict[str, object] = {"on": on.isoformat(), "within_days": args.within_days,
                                  "count": len(chased),
                                  "entries": [render_values(cell) for cell in chased]}
    emit(args, payload, "\n".join(_standing_line(cell) for cell in chased)
         or f"nothing to chase on {on.isoformat()}", out)
    return 1 if chased else 0


def _check(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    verdict = CompetencyStore(store).check_actor(
        args.operator_name, CompetencyArea.parse(args.area), on_date(args))
    if verdict.authorised:
        text = (f"{verdict.operator_name} is competent for {verdict.area.value}"
                f" on {verdict.on.isoformat()}")
    else:
        text = (f"{verdict.operator_name} is not competent for {verdict.area.value}"
                f" on {verdict.on.isoformat()}: {', '.join(verdict.reason_codes)}")
    emit(args, {"authorisation": render_values(verdict)}, text, out)
    return 0 if verdict.authorised else 1


_HANDLERS = {"define": _define, "staff-add": _staff_add, "train": _train,
             "assess": _record_assessment, "matrix": _matrix, "overdue": _renewal_chase,
             "check": _check}

AREA = DbArea("competency", register, area_run(_HANDLERS, "competency_command"))
