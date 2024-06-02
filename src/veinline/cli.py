"""Thin command-line layer: parse, call, format.

Business rules live in the domain modules and persistence in the store;
this module only translates arguments into calls and results into text
or JSON, applying the exit-code contract from ``veinline.errors``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import TextIO

import structlog

from veinline import __version__
from veinline.blood import BloodGroup, ComponentType, compatible, compatible_donor_groups
from veinline.donors import Donor, Sex, evaluate_eligibility
from veinline.errors import ValidationError, VeinlineError
from veinline.store import Store

log: structlog.stdlib.BoundLogger = structlog.get_logger("veinline")


def _parse_date(text: str, field: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(
            f"{field} must be an ISO date (YYYY-MM-DD), got {text!r}", code="bad_date"
        ) from exc


def _donor_payload(donor: Donor) -> dict[str, object]:
    return {
        "donor_id": donor.donor_id,
        "full_name": donor.full_name,
        "blood_group": donor.blood_group.value,
        "date_of_birth": donor.date_of_birth.isoformat(),
        "sex": donor.sex.value,
        "weight_kg": donor.weight_kg,
        "contact": donor.contact,
        "deferred_until": donor.deferred_until.isoformat() if donor.deferred_until else None,
        "deferral_reason": donor.deferral_reason,
        "permanently_deferred": donor.permanently_deferred,
    }


def _emit(payload: dict[str, object], *, as_json: bool, text: str, out: TextIO) -> None:
    if as_json:
        out.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    else:
        out.write(text + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="veinline",
        description="Operations CLI for a blood transfusion service.",
    )
    parser.add_argument("--version", action="version", version=f"veinline {__version__}")
    parser.add_argument("--db", default="veinline.db", help="database file (default: %(default)s)")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument(
        "--actor",
        default="",
        help="who is performing a mutation; required for writes and audited",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create or migrate the database")

    donor = sub.add_parser("donor", help="donor registration and assessment")
    donor_sub = donor.add_subparsers(dest="donor_command", required=True)
    add = donor_sub.add_parser("add", help="register a donor")
    add.add_argument("--id", required=True, help="unique donor identifier")
    add.add_argument("--name", required=True, help="donor full name")
    add.add_argument("--blood-group", required=True, help="for example O- or AB+")
    add.add_argument("--date-of-birth", required=True, help="ISO date, YYYY-MM-DD")
    add.add_argument("--sex", default="unspecified", help="female, male, or unspecified")
    add.add_argument("--weight-kg", type=float, default=None)
    add.add_argument("--contact", default="")
    listing = donor_sub.add_parser("list", help="list registered donors")
    listing.add_argument("--blood-group", default=None)
    listing.add_argument("--limit", type=int, default=100)
    listing.add_argument("--offset", type=int, default=0)
    show = donor_sub.add_parser("show", help="show one donor")
    show.add_argument("donor_id")
    assess = donor_sub.add_parser("assess", help="assess donation eligibility")
    assess.add_argument("donor_id")
    assess.add_argument("--on", default=None, help="assessment date, YYYY-MM-DD")
    assess.add_argument("--haemoglobin", type=int, default=None, help="haemoglobin in g/L")
    assess.add_argument("--platelets", action="store_true", help="assess for platelet donation")

    compat = sub.add_parser("compat", help="blood compatibility questions")
    compat_sub = compat.add_subparsers(dest="compat_command", required=True)
    check = compat_sub.add_parser("check", help="can this donor supply this recipient?")
    check.add_argument("--donor", required=True)
    check.add_argument("--recipient", required=True)
    check.add_argument("--component", required=True)
    donors_for = compat_sub.add_parser("donors-for", help="groups that may supply a recipient")
    donors_for.add_argument("--recipient", required=True)
    donors_for.add_argument("--component", required=True)
    return parser


def _run_donor(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    if args.donor_command == "add":
        donor = Donor(
            donor_id=args.id,
            full_name=args.name,
            blood_group=BloodGroup.parse(args.blood_group),
            date_of_birth=_parse_date(args.date_of_birth, "date-of-birth"),
            sex=Sex.parse(args.sex),
            weight_kg=args.weight_kg,
            contact=args.contact,
        )
        store.add_donor(donor, actor=args.actor)
        log.info("donor.registered", donor_id=donor.donor_id, actor=args.actor)
        _emit(
            {"donor": _donor_payload(donor)},
            as_json=args.json,
            text=f"registered donor {donor.donor_id} ({donor.blood_group.value})",
            out=out,
        )
        return 0
    if args.donor_command == "list":
        group = BloodGroup.parse(args.blood_group) if args.blood_group else None
        donors = store.list_donors(blood_group=group, limit=args.limit, offset=args.offset)
        lines = [f"{d.donor_id}\t{d.blood_group.value}\t{d.full_name}" for d in donors] or [
            "no donors registered"
        ]
        _emit(
            {"donors": [_donor_payload(d) for d in donors], "count": len(donors)},
            as_json=args.json,
            text="\n".join(lines),
            out=out,
        )
        return 0
    if args.donor_command == "show":
        donor = store.get_donor(args.donor_id)
        _emit(
            {"donor": _donor_payload(donor)},
            as_json=args.json,
            text=f"{donor.donor_id}\t{donor.blood_group.value}\t{donor.full_name}",
            out=out,
        )
        return 0
    # assess
    donor = store.get_donor(args.donor_id)
    on = _parse_date(args.on, "on") if args.on else date.today()
    result = evaluate_eligibility(
        donor,
        on=on,
        haemoglobin_g_l=args.haemoglobin,
        for_platelets=args.platelets,
    )
    payload: dict[str, object] = {
        "donor_id": donor.donor_id,
        "on": on.isoformat(),
        "eligible": result.eligible,
        "reason_codes": list(result.reason_codes),
        "reassess_on": result.reassess_on.isoformat() if result.reassess_on else None,
        "notes": list(result.notes),
    }
    if result.eligible:
        text = f"{donor.donor_id} is eligible to donate on {on.isoformat()}"
    else:
        text = f"{donor.donor_id} is not eligible on {on.isoformat()}: " + ", ".join(
            result.reason_codes
        )
        if result.reassess_on:
            text += f" (reassess on {result.reassess_on.isoformat()})"
    _emit(payload, as_json=args.json, text=text, out=out)
    return 0 if result.eligible else 1


def _run_compat(args: argparse.Namespace, out: TextIO) -> int:
    recipient = BloodGroup.parse(args.recipient)
    component = ComponentType.parse(args.component)
    if args.compat_command == "check":
        donor = BloodGroup.parse(args.donor)
        answer = compatible(donor, recipient, component)
        payload: dict[str, object] = {
            "donor": donor.value,
            "recipient": recipient.value,
            "component": component.value,
            "compatible": answer,
        }
        verdict = "compatible" if answer else "not compatible"
        _emit(
            payload,
            as_json=args.json,
            text=f"{donor.value} {component.value} for {recipient.value}: {verdict}",
            out=out,
        )
        return 0 if answer else 1
    groups = compatible_donor_groups(recipient, component)
    _emit(
        {
            "recipient": recipient.value,
            "component": component.value,
            "donor_groups": [group.value for group in groups],
        },
        as_json=args.json,
        text=", ".join(group.value for group in groups),
        out=out,
    )
    return 0


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    stream = out if out is not None else sys.stdout
    try:
        if args.command == "compat":
            return _run_compat(args, stream)
        with Store(Path(args.db)) as store:
            if args.command == "init":
                _emit(
                    {"db": args.db, "schema_version": store.schema_version},
                    as_json=args.json,
                    text=f"database ready at {args.db} (schema {store.schema_version})",
                    out=stream,
                )
                return 0
            return _run_donor(args, store, stream)
    except VeinlineError as exc:
        if args.json:
            stream.write(
                json.dumps({"error": exc.code, "message": exc.message}, sort_keys=True) + "\n"
            )
        else:
            sys.stderr.write(f"error [{exc.code}]: {exc.message}\n")
        return exc.exit_status


if __name__ == "__main__":
    raise SystemExit(main())
