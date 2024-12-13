"""Apheresis commands: machines, booking, lifecycle, schedule, use."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.apheresis import (
    ApheresisMachine,
    Appointment,
    MachineStatus,
    Procedure,
)
from veinline.apheresis_store import ApheresisStore
from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_datetime_argument,
    add_notes_argument,
    add_page_arguments,
    at_moment,
    emit,
    emit_record,
    emit_records,
    emit_scoped_listing,
    log,
)
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_datetime


def _machine_line(machine: ApheresisMachine) -> str:
    return (f"{machine.machine_id}\t{machine.site}\t{machine.status.value}"
            f"\t{','.join(machine.procedures)}")


def _appointment_line(appointment: Appointment) -> str:
    return (f"{appointment.appointment_id}\t{appointment.starts_at.isoformat()}"
            f"\t{appointment.donor_id}\t{appointment.machine_id}"
            f"\t{appointment.procedure.value}\t{appointment.status.value}")


def _appointment_payload(appointment: Appointment) -> dict[str, object]:
    rendered = render_values(appointment)
    rendered["ends_at"] = appointment.ends_at.isoformat()
    rendered["buffered_until"] = appointment.buffered_end.isoformat()
    return rendered


def register(sub: SubParsers) -> None:
    apheresis = sub.add_parser("apheresis", help="apheresis appointment scheduling")
    commands = apheresis.add_subparsers(dest="apheresis_command", required=True)
    machine_add = commands.add_parser("machine-add", help="register an apheresis machine")
    machine_add.add_argument("--id", required=True, help="unique machine identifier")
    machine_add.add_argument("--site", required=True, help="site the machine sits at")
    machine_add.add_argument("--procedures", required=True,
                             help="comma list: platelet,plasma,red_cell_exchange")
    add_notes_argument(machine_add)
    machine_list = commands.add_parser("machine-list", help="list apheresis machines")
    machine_list.add_argument("--site", default=None)
    machine_list.add_argument("--status", default=None, help="active, maintenance, or retired")
    machine_list.add_argument("--procedure", default=None, help="only machines supporting it")
    add_page_arguments(machine_list)
    machine_status = commands.add_parser("machine-status", help="move a machine's status")
    machine_status.add_argument("machine_id")
    machine_status.add_argument("--status", required=True,
                                help="active, maintenance, or retired")
    add_at_argument(machine_status)
    book = commands.add_parser("book", help="book an apheresis appointment")
    book.add_argument("--id", required=True, help="unique appointment identifier")
    book.add_argument("--donor", required=True, help="donor identifier")
    book.add_argument("--machine", required=True, help="machine identifier")
    book.add_argument("--procedure", required=True,
                      help="platelet, plasma, or red_cell_exchange")
    add_datetime_argument(book, "--starts-at", required=True)
    add_at_argument(book)
    add_notes_argument(book)
    for name, help_text in (("cancel", "cancel a booked appointment"),
                            ("check-in", "check a donor in for their appointment"),
                            ("complete", "complete a checked-in appointment"),
                            ("no-show", "mark a booked donor as not attending")):
        move = commands.add_parser(name, help=help_text)
        move.add_argument("appointment_id")
        add_at_argument(move)
    schedule = commands.add_parser("schedule", help="one day's apheresis schedule")
    schedule.add_argument("--date", required=True, help="schedule date, YYYY-MM-DD")
    schedule.add_argument("--machine", default=None)
    schedule.add_argument("--site", default=None)
    utilisation = commands.add_parser("utilisation", help="booked minutes per machine for a day")
    utilisation.add_argument("--date", required=True, help="utilisation date, YYYY-MM-DD")
    utilisation.add_argument("--machine", default=None)
    utilisation.add_argument("--site", default=None)
    utilisation.add_argument("--available-minutes", type=int, default=480,
                             help="available machine minutes that day (default: 480)")


def _run_machine(args: argparse.Namespace, apheresis: ApheresisStore, command: str,
                 out: TextIO) -> int:
    if command == "machine-add":
        procedures = tuple(part.strip() for part in args.procedures.split(",") if part.strip())
        machine = ApheresisMachine(args.id, args.site, procedures, notes=args.notes)
        created = apheresis.register_machine(machine, actor=args.actor)
        log.info("apheresis.machine_registered", machine_id=created.machine_id, actor=args.actor)
        emit_record(args, "machine", created, _machine_line(created), out)
        return 0
    if command == "machine-list":
        listed = apheresis.list_machines(
            site=args.site, status=MachineStatus.parse(args.status) if args.status else None,
            procedure=Procedure.parse(args.procedure) if args.procedure else None,
            limit=args.limit, offset=args.offset)
        emit_records(args, "machines", listed, _machine_line, "no machines found", out=out)
        return 0
    if command == "machine-status":
        moved = apheresis.transition_machine(args.machine_id, MachineStatus.parse(args.status),
                                             actor=args.actor, at=at_moment(args))
        emit_record(args, "machine", moved, _machine_line(moved), out)
        return 0
    raise AssertionError(f"unhandled machine command {command}")


def _run_appointment(args: argparse.Namespace, apheresis: ApheresisStore, command: str,
                     out: TextIO) -> int:
    if command in ("cancel", "check-in", "complete", "no-show"):
        moves = {"cancel": apheresis.cancel, "check-in": apheresis.check_in,
                 "complete": apheresis.complete, "no-show": apheresis.no_show}
        moved_appt = moves[command](args.appointment_id, actor=args.actor, at=at_moment(args))
        emit(args, {"appointment": _appointment_payload(moved_appt)},
             _appointment_line(moved_appt), out)
        return 0
    if command == "schedule":
        day = parse_date(args.date, "date")
        entries = apheresis.day_schedule(day, machine_id=args.machine, site=args.site)
        emit_scoped_listing(args, "appointments", [_appointment_payload(a) for a in entries],
                            [_appointment_line(a) for a in entries],
                            f"no apheresis appointments on {day.isoformat()}", out=out,
                            date=day.isoformat(), machine_id=args.machine, site=args.site)
        return 0
    if command == "utilisation":
        use_day = parse_date(args.date, "date")
        rows = apheresis.utilisation(use_day, machine_id=args.machine, site=args.site,
                                     available_minutes=args.available_minutes)
        lines = [f"{row.machine_id}\t{row.site}\t{row.booked_minutes}/{row.available_minutes}"
                 f" minutes\t{row.percent:.1f}%\t{row.appointments} appointments"
                 for row in rows]
        emit_scoped_listing(args, "utilisation", [render_values(row) for row in rows], lines,
                            f"no machines to report on {use_day.isoformat()}", out=out,
                            date=use_day.isoformat())
        return 0
    procedure = Procedure.parse(args.procedure)
    appointment = Appointment(args.id, args.donor, args.machine, procedure,
                              parse_datetime(args.starts_at, "starts-at"),
                              procedure.duration_minutes, notes=args.notes)
    booked = apheresis.book_appointment(appointment, actor=args.actor, now=at_moment(args))
    log.info("apheresis.booked", appointment_id=booked.appointment_id, actor=args.actor)
    emit(args, {"appointment": _appointment_payload(booked)}, _appointment_line(booked), out)
    return 0


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    apheresis = ApheresisStore(store)
    command: str = args.apheresis_command
    if command.startswith("machine-"):
        return _run_machine(args, apheresis, command, out)
    return _run_appointment(args, apheresis, command, out)


AREA = DbArea("apheresis", register, run)
