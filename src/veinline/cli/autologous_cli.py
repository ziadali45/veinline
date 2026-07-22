"""Autologous predeposit commands: enrol, bank, transition, standing.

``enrol`` answers with the schedule verdict (exit 1 when the calendar
cannot bank the requested units in date), ``bank`` records one
donation under every programme gate, and ``transfuse`` / ``discard`` /
``expire`` move a unit to its terminal state -- there is deliberately
no command that releases a unit to general inventory. ``standing``
judges the banked reserve against an operating day, which is how a
postponed surgery surfaces its shortfall. Bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import autologous as au
from veinline.autologous_store import AutologousStore
from veinline.cli import common as cli
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "autologous", "autologous predeposit programmes")
    enrol = commands.add_parser(
        "enrol", help="enrol a programme; exit 1 when the schedule is infeasible")
    enrol.add_argument("programme_id")
    cli.add_patient_ref_argument(enrol)
    enrol.add_argument("--surgery-on", required=True, help="operating day, YYYY-MM-DD")
    enrol.add_argument("--units", type=int, required=True,
                       help=f"units to bank, 1..{au.MAX_UNITS}")
    enrol.add_argument("--enrolled-on", default=None,
                       help="enrolment date, YYYY-MM-DD (default: --at date)")
    cli.add_mutation_arguments(enrol)
    bank = commands.add_parser("bank", help="bank one predeposit donation")
    bank.add_argument("unit_id")
    bank.add_argument("--programme", required=True, help="programme identifier")
    bank.add_argument("--donated-on", required=True, help="donation date, YYYY-MM-DD")
    bank.add_argument("--haemoglobin", required=True,
                      help="haemoglobin g/L, exact (e.g. 128 or 255/2)")
    cli.add_mutation_arguments(bank)
    for verb, target in (("transfuse", au.UnitStatus.TRANSFUSED),
                         ("discard", au.UnitStatus.DISCARDED),
                         ("expire", au.UnitStatus.EXPIRED)):
        command = commands.add_parser(verb, help=f"move a unit to {target.value}")
        command.add_argument("unit_id")
        command.add_argument("--on", required=True, help="effective date, YYYY-MM-DD")
        cli.add_mutation_arguments(command)
    standing = commands.add_parser(
        "standing", help="reserve against an operating day; exit 1 on shortfall")
    standing.add_argument("programme_id")
    standing.add_argument("--surgery-on", default=None,
                          help="operating day, YYYY-MM-DD (default: scheduled)")
    listing = commands.add_parser("list", help="list programmes")
    listing.add_argument("--status", default=None,
                         help="active, completed, or cancelled")
    cli.add_page_arguments(listing)


def _plan_payload(plan: au.ScheduleAssessment) -> dict[str, object]:
    return {"feasible": plan.feasible, "reason_codes": list(plan.reason_codes),
            "latest_start_on": plan.latest_start_on.isoformat(),
            "slots": [render_values(slot) for slot in plan.slots]}


def _enrol(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    programme = au.AutologousProgramme(
        programme_id=args.programme_id, patient_ref=args.ref,
        surgery_on=parse_date(args.surgery_on, "surgery_on"),
        units_requested=args.units,
        enrolled_on=(parse_date(args.enrolled_on, "enrolled_on")
                     if args.enrolled_on else at.date()),
        actor=args.actor, notes=args.notes)
    plan = AutologousStore(store).enrol(programme, at=at, actor=args.actor)
    slots = " ".join(slot.donate_on.isoformat() for slot in plan.slots)
    text = (f"{programme.programme_id}\t{programme.patient_ref}"
            f"\tsurgery {programme.surgery_on.isoformat()}"
            f"\tunits {programme.units_requested}\tfeasible {plan.feasible}"
            f"\tslots {slots}\treasons {','.join(plan.reason_codes) or '-'}")
    cli.emit(args, {"programme": render_values(programme), "schedule": _plan_payload(plan)},
             text, out)
    return 0 if plan.feasible else 1


def _bank(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    unit = AutologousStore(store).bank(
        args.unit_id, args.programme,
        donated_on=parse_date(args.donated_on, "donated_on"),
        haemoglobin_g_l=cli.exact_fraction(args.haemoglobin, "haemoglobin"),
        at=cli.at_moment(args), actor=args.actor)
    text = (f"{unit.unit_id}\tprogramme {unit.programme_id}"
            f"\tdonated {unit.donated_on.isoformat()}"
            f"\texpires {unit.expires_on.isoformat()}\t{unit.status.value}")
    return cli.emit(args, {"unit": render_values(unit)}, text, out)


def _transition(target: au.UnitStatus) -> cli.Handler:
    def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        unit = AutologousStore(store).transition(
            args.unit_id, target, on=parse_date(args.on, "on"),
            at=cli.at_moment(args), actor=args.actor)
        text = f"{unit.unit_id}\tprogramme {unit.programme_id}\t{unit.status.value}"
        return cli.emit(args, {"unit": render_values(unit)}, text, out)

    return run


def _standing(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = AutologousStore(store)
    programme = area.get_programme(args.programme_id)
    surgery_on = (parse_date(args.surgery_on, "surgery_on")
                  if args.surgery_on else programme.surgery_on)
    reserve = area.reserve(args.programme_id, surgery_on=surgery_on)
    units = area.units(args.programme_id)
    payload: dict[str, object] = {
        "programme": render_values(programme),
        "surgery_on": surgery_on.isoformat(),
        "reserve": render_values(reserve),
        "units": [render_values(unit) for unit in units],
    }
    text = (f"{programme.programme_id}\tsurgery {surgery_on.isoformat()}"
            f"\tusable {reserve.usable}\texpiring {reserve.expiring_before}"
            f"\tshortfall {reserve.shortfall}"
            f"\treasons {','.join(reserve.reason_codes) or '-'}")
    return cli.emit_verdict(args, payload, text, out, ok=not (reserve.shortfall))


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    programmes = AutologousStore(store).list_programmes(
        status=cli.parse_or_none(au.ProgrammeStatus, args.status),
        **cli.page_kwargs(args))
    lines = [f"{item.programme_id}\t{item.patient_ref}"
             f"\tsurgery {item.surgery_on.isoformat()}"
             f"\tunits {item.units_requested}\t{item.status.value}"
             for item in programmes]
    return cli.emit_listing(args, "programmes",
                            [render_values(item) for item in programmes],
                            lines, "no programmes", out=out)


AREA = cli.DbArea("autologous", register, cli.area_run(
    {"enrol": _enrol, "bank": _bank,
     "transfuse": _transition(au.UnitStatus.TRANSFUSED),
     "discard": _transition(au.UnitStatus.DISCARDED),
     "expire": _transition(au.UnitStatus.EXPIRED),
     "standing": _standing, "list": _list}, "autologous_command"))
