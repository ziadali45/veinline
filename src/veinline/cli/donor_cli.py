"""Donor registration, listing, and eligibility assessment commands."""

from __future__ import annotations

import argparse
from datetime import date
from typing import TYPE_CHECKING, TextIO

from veinline.blood import BloodGroup
from veinline.cli.common import emit, iso_or_none, log, require_store
from veinline.donors import Donor, Sex, evaluate_eligibility
from veinline.timeutil import parse_date

if TYPE_CHECKING:
    from veinline.store import Store

COMMAND = "donor"
NEEDS_DB = True


def donor_payload(donor: Donor) -> dict[str, object]:
    return {
        "donor_id": donor.donor_id,
        "full_name": donor.full_name,
        "blood_group": donor.blood_group.value,
        "date_of_birth": donor.date_of_birth.isoformat(),
        "sex": donor.sex.value,
        "weight_kg": donor.weight_kg,
        "contact": donor.contact,
        "deferred_until": iso_or_none(donor.deferred_until),
        "deferral_reason": donor.deferral_reason,
        "permanently_deferred": donor.permanently_deferred,
    }


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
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


def run(args: argparse.Namespace, store_or_none: Store | None, out: TextIO) -> int:
    store = require_store(store_or_none)
    if args.donor_command == "add":
        donor = Donor(
            donor_id=args.id,
            full_name=args.name,
            blood_group=BloodGroup.parse(args.blood_group),
            date_of_birth=parse_date(args.date_of_birth, "date-of-birth"),
            sex=Sex.parse(args.sex),
            weight_kg=args.weight_kg,
            contact=args.contact,
        )
        store.add_donor(donor, actor=args.actor)
        log.info("donor.registered", donor_id=donor.donor_id, actor=args.actor)
        emit(
            args,
            {"donor": donor_payload(donor)},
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
        emit(
            args,
            {"donors": [donor_payload(d) for d in donors], "count": len(donors)},
            text="\n".join(lines),
            out=out,
        )
        return 0
    if args.donor_command == "show":
        donor = store.get_donor(args.donor_id)
        emit(
            args,
            {"donor": donor_payload(donor)},
            text=f"{donor.donor_id}\t{donor.blood_group.value}\t{donor.full_name}",
            out=out,
        )
        return 0
    # assess
    donor = store.get_donor(args.donor_id)
    on = parse_date(args.on, "on") if args.on else date.today()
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
    emit(args, payload, text, out)
    return 0 if result.eligible else 1
