"""Hospital customer commands: register, list, show, suspend/close."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_notes_argument,
    add_page_arguments,
    emit_record,
    emit_records,
    log,
)
from veinline.hospital_store import HospitalStore
from veinline.orders import Hospital, HospitalStatus
from veinline.store import Store


def _line(hospital: Hospital) -> str:
    return f"{hospital.hospital_id}\t{hospital.status.value}\t{hospital.name}"


def _emit_hospital(args: argparse.Namespace, hospital: Hospital, out: TextIO) -> int:
    emit_record(args, "hospital", hospital, _line(hospital), out)
    return 0


def register(sub: SubParsers) -> None:
    hospital = sub.add_parser("hospital", help="hospital customers")
    commands = hospital.add_subparsers(dest="hospital_command", required=True)
    add = commands.add_parser("add", help="register a hospital")
    add.add_argument("--id", required=True, help="unique hospital identifier")
    add.add_argument("--name", required=True, help="hospital name")
    add.add_argument("--contact", default="", help="ordering contact")
    add_notes_argument(add)
    listing = commands.add_parser("list", help="list hospitals")
    listing.add_argument("--status", default=None, help="active, suspended, or closed")
    add_page_arguments(listing)
    show = commands.add_parser("show", help="show one hospital")
    show.add_argument("hospital_id")
    status = commands.add_parser("status", help="suspend, reactivate, or close a hospital")
    status.add_argument("hospital_id")
    status.add_argument("status", help="active, suspended, or closed")


def _add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    hospital = Hospital(args.id, args.name, contact=args.contact, notes=args.notes)
    created = HospitalStore(store).create_hospital(hospital, actor=args.actor)
    log.info("hospital.registered", hospital_id=created.hospital_id, actor=args.actor)
    return _emit_hospital(args, created, out)


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = HospitalStatus.parse(args.status) if args.status else None
    hospitals = HospitalStore(store).list_hospitals(
        status=status, limit=args.limit, offset=args.offset
    )
    emit_records(args, "hospitals", hospitals, _line, "no hospitals found", out=out)
    return 0


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _emit_hospital(args, HospitalStore(store).get_hospital(args.hospital_id), out)


def _status(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    changed = HospitalStore(store).transition_hospital(
        args.hospital_id, HospitalStatus.parse(args.status), actor=args.actor
    )
    return _emit_hospital(args, changed, out)


_HANDLERS = {"add": _add, "list": _list, "show": _show, "status": _status}


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _HANDLERS[args.hospital_command](args, store, out)


AREA = DbArea("hospital", register, run)
