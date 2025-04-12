"""Therapeutic apheresis commands: patients, courses, sessions, volumes.

``volume`` is the prescription question on its own -- from a
registered patient or a bare weight and haematocrit -- and answers
with the exact fraction beside the rounded target and the
replacement presentations to have on hand. Invalid input exits 2
and a refused recording exits 1, as everywhere else.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import therapeutic as th
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.records import render_values
from veinline.store import Store
from veinline.therapeutic_store import CoursePlan, TherapeuticStore
from veinline.timeutil import parse_date, utc_now

_PROCEDURES = ("plasma_exchange, red_cell_exchange, platelet_depletion, "
               "leukodepletion, photopheresis")


def _patient_line(patient: th.TherapeuticPatient) -> str:
    return (f"{patient.patient_ref}\t{patient.diagnosis.value}\t{patient.weight_grams}g"
            f"\thaematocrit {patient.haematocrit}\tplasma {patient.plasma_volume_ml}ml")


def _course_line(plan: CoursePlan, progress: th.CourseProgress) -> str:
    course = plan.course
    return (f"{course.course_id}\t{course.patient_ref}\t{course.procedure.value}"
            f"\t{progress.completed_sessions}/{course.planned_sessions} sessions"
            f"\tevery {course.interval_days}d from {course.starts_on.isoformat()}"
            f"\ttarget {plan.prescription.target_ml}ml"
            f"\t{plan.requirement.units} x {plan.requirement.kind.value}"
            f"\t{course.status.value}")


def _replacement_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--replacement", default=None,
                        help="albumin, plasma, red_cells, or none (default by procedure)")


def _multiple_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--plasma-volumes", default="1",
                        help="plasma volumes per session, e.g. 1.5 (plasma exchange)")
    parser.add_argument("--fraction-remaining", default="0.3",
                        help="patient-cell fraction to leave, e.g. 0.3 (red-cell exchange)")
    parser.add_argument("--blood-volumes", default=None,
                        help="blood volumes processed (depletion/photopheresis)")


def register(sub: cli.SubParsers) -> None:
    therapeutic = sub.add_parser("therapeutic", help="therapeutic apheresis patients and courses")
    commands = therapeutic.add_subparsers(dest="therapeutic_command", required=True)
    add = commands.add_parser("patient-add", help="register a therapeutic patient")
    add.add_argument("--ref", required=True, help="hospital patient reference, never a name")
    add.add_argument("--diagnosis", required=True,
                     help="neurological, haematological, renal, rheumatological, "
                          "transplant, metabolic, or other")
    add.add_argument("--weight-kg", required=True, help="exact weight, for example 70.5")
    add.add_argument("--haematocrit", required=True, help="decimal fraction, for example 0.42")
    cli.add_mutation_arguments(add)
    patients = commands.add_parser("patients", help="list therapeutic patients")
    patients.add_argument("--diagnosis", default=None)
    cli.add_page_arguments(patients)
    course = commands.add_parser("course-add", help="open a treatment course")
    course.add_argument("--id", required=True, help="unique course identifier")
    course.add_argument("--patient", required=True, help="registered patient reference")
    course.add_argument("--procedure", required=True, help=_PROCEDURES)
    course.add_argument("--sessions", type=int, required=True, help="planned sessions")
    course.add_argument("--interval-days", type=int, required=True, help="days between sessions")
    course.add_argument("--starts-on", required=True, help="first session date, YYYY-MM-DD")
    _replacement_argument(course)
    _multiple_arguments(course)
    cli.add_mutation_arguments(course)
    courses = commands.add_parser("courses", help="list treatment courses with progress")
    courses.add_argument("--patient", default=None)
    courses.add_argument("--status", default=None, help="active, completed, or cancelled")
    courses.add_argument("--procedure", default=None, help=_PROCEDURES)
    cli.add_page_arguments(courses)
    volume = commands.add_parser("volume", help="prescription volume for one session")
    volume.add_argument("--patient", default=None, help="registered patient reference")
    volume.add_argument("--weight-kg", default=None, help="exact weight, for example 70")
    volume.add_argument("--haematocrit", default=None, help="decimal fraction, for example 0.42")
    volume.add_argument("--procedure", required=True, help=_PROCEDURES)
    _replacement_argument(volume)
    _multiple_arguments(volume)
    _register_sessions(commands)


def _register_sessions(commands: cli.SubParsers) -> None:
    record = commands.add_parser("session-record", help="record a performed session")
    record.add_argument("--id", required=True, help="unique session identifier")
    record.add_argument("--course", required=True, help="treatment course identifier")
    record.add_argument("--machine", required=True, help="apheresis machine identifier")
    record.add_argument("--processed-ml", type=int, required=True,
                        help="volume on the procedure's basis (see volume)")
    record.add_argument("--replacement", default=None,
                        help="replacement kind (default: the course's)")
    record.add_argument("--replacement-units", type=int, default=None,
                        help="presentations given (default: enough to cover)")
    record.add_argument("--outcome", default="completed", help="completed or stopped")
    cli.add_mutation_arguments(record)
    sessions = commands.add_parser("sessions", help="list recorded sessions")
    sessions.add_argument("--course", default=None)
    sessions.add_argument("--patient", default=None)
    cli.add_page_arguments(sessions)
    adverse = commands.add_parser("adverse-record", help="record an adverse event in a session")
    adverse.add_argument("--id", required=True, help="unique event identifier")
    adverse.add_argument("--session", required=True, help="session identifier")
    adverse.add_argument("--kind", required=True,
                         help="hypotension, citrate_toxicity, allergic_reaction, "
                              "vascular_access, bleeding, fever, or other")
    adverse.add_argument("--severity", required=True, help="mild, moderate, or severe")
    adverse.add_argument("--action", required=True, help="what was done about it")
    cli.add_mutation_arguments(adverse)


def _multiples(args: argparse.Namespace) -> dict[str, Fraction | None]:
    return {"plasma_volumes": th.parse_fraction(args.plasma_volumes, "plasma_volumes"),
            "fraction_remaining": th.parse_fraction(args.fraction_remaining,
                                                    "fraction_remaining"),
            "blood_volumes": (th.parse_fraction(args.blood_volumes, "blood_volumes")
                              if args.blood_volumes else None)}


def _procedure(args: argparse.Namespace) -> th.TherapeuticProcedure:
    return th.TherapeuticProcedure.parse(args.procedure)


def _weight_and_haematocrit(args: argparse.Namespace) -> tuple[int, Fraction]:
    return th.parse_weight_kg(args.weight_kg), th.parse_haematocrit(args.haematocrit)


def _replacement(args: argparse.Namespace,
                 procedure: th.TherapeuticProcedure) -> th.ReplacementKind:
    return (th.ReplacementKind.parse(args.replacement) if args.replacement
            else th.default_replacement(procedure))


def _patient_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    grams, haematocrit = _weight_and_haematocrit(args)
    patient = th.TherapeuticPatient(args.ref, th.DiagnosisCategory.parse(args.diagnosis),
                                    grams, haematocrit, cli.at_moment(args), args.actor,
                                    args.notes)
    created = TherapeuticStore(store).register_patient(patient, actor=args.actor)
    cli.log.info("therapeutic.patient_registered", patient_ref=created.patient_ref,
                 actor=args.actor)
    cli.emit_record(args, "patient", created, _patient_line(created), out)
    return 0


def _patients(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    diagnosis = cli.parse_or_none(th.DiagnosisCategory, args.diagnosis)
    found = TherapeuticStore(store).list_patients(diagnosis=diagnosis, **cli.page_kwargs(args))
    cli.emit_records(args, "patients", found, _patient_line, "no patients found", out=out)
    return 0


def _course_payload(plan: CoursePlan, progress: th.CourseProgress) -> dict[str, object]:
    payload = render_values(plan.course)
    payload.update({"target_ml": plan.prescription.target_ml,
                    "replacement_units": plan.requirement.units,
                    "completed_sessions": progress.completed_sessions,
                    "stopped_sessions": progress.stopped_sessions,
                    "remaining_sessions": progress.remaining_sessions,
                    "next_due_on": cli.iso_or_none(progress.next_due_on),
                    "adverse_events": progress.adverse_events,
                    "planned_dates": [day.isoformat()
                                      for day in th.planned_dates(plan.course)]})
    return payload


def _course_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    procedure = _procedure(args)
    course = th.TreatmentCourse(args.id, args.patient, procedure, args.sessions,
                                args.interval_days, parse_date(args.starts_on, "starts_on"),
                                _replacement(args, procedure), notes=args.notes,
                                **_multiples(args))  # type: ignore[arg-type]
    plan = TherapeuticStore(store).add_course(course, actor=args.actor, at=cli.at_moment(args))
    progress = TherapeuticStore(store).progress(course.course_id)
    cli.log.info("therapeutic.course_opened", course_id=course.course_id, actor=args.actor)
    cli.emit(args, {"course": _course_payload(plan, progress)},
             _course_line(plan, progress), out)
    return 0


def _courses(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    therapeutic = TherapeuticStore(store)
    found = therapeutic.list_courses(patient_ref=args.patient,
                                     status=cli.parse_or_none(th.CourseStatus, args.status),
                                     procedure=cli.parse_or_none(th.TherapeuticProcedure,
                                                                 args.procedure),
                                     **cli.page_kwargs(args))
    plans = [(therapeutic.course_plan(course.course_id),
              therapeutic.progress(course.course_id)) for course in found]
    cli.emit_listing(args, "courses", [_course_payload(plan, progress)
                                       for plan, progress in plans],
                     [_course_line(plan, progress) for plan, progress in plans],
                     "no courses found", out=out)
    return 0


def _volume_patient(args: argparse.Namespace, store: Store) -> th.TherapeuticPatient:
    if args.patient:
        if args.weight_kg or args.haematocrit:
            reject("give --patient or --weight-kg/--haematocrit, not both",
                   "volume_patient_ambiguous")
        return TherapeuticStore(store).get_patient(args.patient)
    if not (args.weight_kg and args.haematocrit):
        reject("give --patient or both --weight-kg and --haematocrit", "volume_patient_required")
    grams, haematocrit = _weight_and_haematocrit(args)
    return th.TherapeuticPatient("volume", th.DiagnosisCategory.OTHER, grams, haematocrit,
                                 utc_now(), "volume")


def _volume(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    patient = _volume_patient(args, store)
    procedure = _procedure(args)
    plan = th.prescribe(patient, procedure, **_multiples(args))  # type: ignore[arg-type]
    need = th.replacement_requirement(procedure, _replacement(args, procedure), plan.target_ml)
    payload: dict[str, object] = {
        "patient_ref": patient.patient_ref if args.patient else None,
        "procedure": procedure.value, "volume_basis": procedure.volume_basis,
        "weight_grams": patient.weight_grams, "haematocrit": str(patient.haematocrit),
        "total_blood_volume_ml": cli.fraction_payload(patient.total_blood_volume_ml, decimal=True),
        "plasma_volume_ml": cli.fraction_payload(patient.plasma_volume_ml, decimal=True),
        "red_cell_volume_ml": cli.fraction_payload(patient.red_cell_volume_ml, decimal=True),
        "exact_ml": cli.fraction_payload(plan.exact_ml, decimal=True),
        "decimal_ml": cli.rounded_decimal_text(plan.decimal_ml),
        "target_ml": plan.target_ml,
        "fraction_remaining": cli.fraction_payload(plan.fraction_remaining, decimal=True),
        "replacement": {"kind": need.kind.value, "units": need.units, "unit_ml": need.unit_ml,
                        "supplied_ml": need.supplied_ml, "surplus_ml": need.surplus_ml},
    }
    text = (f"{procedure.value}\ttarget {plan.target_ml}ml ({procedure.volume_basis})"
            f"\tplasma volume {patient.plasma_volume_ml}ml"
            f"\t{need.units} x {need.kind.value}")
    cli.emit(args, payload, text, out)
    return 0


def _session_line(session: th.TherapeuticSession) -> str:
    return (f"{session.session_id}\t{session.course_id} #{session.sequence}"
            f"\t{session.performed_at.isoformat()}\t{session.machine_id}"
            f"\t{session.processed_ml}ml\t{session.replacement_units} x "
            f"{session.replacement_kind.value}\t{session.outcome.value}")


def _session_record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    course = TherapeuticStore(store).get_course(args.course)
    kind = (th.ReplacementKind.parse(args.replacement) if args.replacement
            else course.replacement_kind)
    units = args.replacement_units
    if units is None:
        units = th.replacement_requirement(course.procedure, kind, args.processed_ml).units
    session = th.TherapeuticSession(args.id, args.course, course.patient_ref, args.machine, 1,
                                    cli.at_moment(args), args.processed_ml, kind, units,
                                    th.SessionOutcome.parse(args.outcome), args.actor, args.notes)
    recorded = TherapeuticStore(store).record_session(session, actor=args.actor)
    progress = TherapeuticStore(store).progress(args.course)
    cli.log.info("therapeutic.session_recorded", session_id=recorded.session_id,
                 course_id=args.course, actor=args.actor)
    payload = {"session": render_values(recorded),
               "remaining_sessions": progress.remaining_sessions,
               "next_due_on": cli.iso_or_none(progress.next_due_on)}
    cli.emit(args, payload, _session_line(recorded), out)
    return 0


def _sessions(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    found = TherapeuticStore(store).list_sessions(course_id=args.course,
                                                  patient_ref=args.patient,
                                                  limit=args.limit, offset=args.offset)
    cli.emit_records(args, "sessions", found, _session_line, "no sessions found", out=out)
    return 0


def _adverse_record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    event = th.AdverseEvent(args.id, args.session, th.AdverseKind.parse(args.kind),
                            th.Severity.parse(args.severity), cli.at_moment(args),
                            args.action, args.actor, args.notes)
    recorded = TherapeuticStore(store).record_adverse_event(event, actor=args.actor)
    text = (f"{recorded.event_id}\t{recorded.session_id}\t{recorded.kind.value}"
            f"\t{recorded.severity.value}\t{recorded.action_taken}")
    cli.emit_record(args, "adverse_event", recorded, text, out)
    return 0


_HANDLERS = {"patient-add": _patient_add, "patients": _patients, "course-add": _course_add,
             "courses": _courses, "volume": _volume, "session-record": _session_record,
             "sessions": _sessions, "adverse-record": _adverse_record}

AREA = cli.DbArea("therapeutic", register, cli.area_run(_HANDLERS, "therapeutic_command"))
