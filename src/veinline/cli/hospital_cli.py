"""Hospital customer commands: register, list, show, suspend/close."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import DbArea, SubParsers, add_page_arguments, emit, emit_listing, log
from veinline.hospital_store import HospitalStore
from veinline.orders import Hospital, HospitalStatus
from veinline.records import render_values
from veinline.store import Store


def _line(hospital: Hospital) -> str:
    return f"{hospital.hospital_id}\t{hospital.status.value}\t{hospital.name}"


def register(sub: SubParsers) -> None:
    hospital = sub.add_parser("hospital", help="hospital customers")
    commands = hospital.add_subparsers(dest="hospital_command", required=True)
    add = commands.add_parser("add", help="register a hospital")
    add.add_argument("--id", required=True, help="unique hospital identifier")
    add.add_argument("--name", required=True, help="hospital name")
    add.add_argument("--contact", default="", help="ordering contact")
    add.add_argument("--notes", default="")
    listing = commands.add_parser("list", help="list hospitals")
    listing.add_argument("--status", default=None, help="active, suspended, or closed")
    add_page_arguments(listing)
    show = commands.add_parser("show", help="show one hospital")
    show.add_argument("hospital_id")
    status = commands.add_parser("status", help="suspend, reactivate, or close a hospital")
    status.add_argument("hospital_id")
    status.add_argument("status", help="active, suspended, or closed")


def _add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    created = HospitalStore(store).create_hospital(
        Hospital(args.id, args.name, contact=args.contact, notes=args.notes),
        actor=args.actor,
    )
    log.info("hospital.registered", hospital_id=created.hospital_id, actor=args.actor)
    emit(args, {"hospital": render_values(created)}, _line(created), out)
    return 0


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = HospitalStatus.parse(args.status) if args.status else None
    hospitals = HospitalStore(store).list_hospitals(
        status=status, limit=args.limit, offset=args.offset
    )
    entries = [render_values(hospital) for hospital in hospitals]
    emit_listing(
        args, "hospitals", entries, [_line(h) for h in hospitals], "no hospitals found", out=out
    )
    return 0


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    hospital = HospitalStore(store).get_hospital(args.hospital_id)
    emit(args, {"hospital": render_values(hospital)}, _line(hospital), out)
    return 0


def _status(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    changed = HospitalStore(store).transition_hospital(
        args.hospital_id, HospitalStatus.parse(args.status), actor=args.actor
    )
    emit(args, {"hospital": render_values(changed)}, _line(changed), out)
    return 0


_HANDLERS = {"add": _add, "list": _list, "show": _show, "status": _status}


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _HANDLERS[args.hospital_command](args, store, out)


AREA = DbArea("hospital", register, run)
