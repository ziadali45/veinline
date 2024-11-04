"""Donor registration, listing, and eligibility assessment commands."""

from __future__ import annotations

import argparse
from datetime import date
from typing import TYPE_CHECKING, TextIO

from veinline.blood import BloodGroup
from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_page_arguments,
    emit_eligibility,
    emit_record,
    emit_records,
    log,
)
from veinline.donors import Donor, Sex, evaluate_eligibility
from veinline.timeutil import parse_date

if TYPE_CHECKING:
    from veinline.store import Store


def _donor_line(donor: Donor) -> str:
    return f"{donor.donor_id}\t{donor.blood_group.value}\t{donor.full_name}"


def register(sub: SubParsers) -> None:
    donor = sub.add_parser("donor", help="donor registration and assessment")
    donor_sub = donor.add_subparsers(dest="donor_command", required=True)
    donor_add = donor_sub.add_parser("add", help="register a donor")
    donor_add.add_argument("--id", required=True, help="unique donor identifier")
    donor_add.add_argument("--name", required=True, help="donor full name")
    donor_add.add_argument("--blood-group", required=True, help="for example O- or AB+")
    donor_add.add_argument("--date-of-birth", required=True, help="ISO date, YYYY-MM-DD")
    donor_add.add_argument("--sex", default="unspecified", help="female, male, or unspecified")
    donor_add.add_argument("--weight-kg", type=float, default=None)
    donor_add.add_argument("--contact", default="")
    donor_listing = donor_sub.add_parser("list", help="list registered donors")
    donor_listing.add_argument("--blood-group", default=None)
    add_page_arguments(donor_listing)
    donor_show = donor_sub.add_parser("show", help="show one donor")
    donor_show.add_argument("donor_id")
    donor_assess = donor_sub.add_parser("assess", help="assess donation eligibility")
    donor_assess.add_argument("donor_id")
    donor_assess.add_argument("--on", default=None, help="assessment date, YYYY-MM-DD")
    donor_assess.add_argument("--haemoglobin", type=int, default=None, help="haemoglobin in g/L")
    platelet_help = "assess for platelet donation"
    donor_assess.add_argument("--platelets", action="store_true", help=platelet_help)


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    if args.donor_command == "add":
        donor = Donor(
            donor_id=args.id, full_name=args.name, blood_group=BloodGroup.parse(args.blood_group),
            date_of_birth=parse_date(args.date_of_birth, "date-of-birth"), sex=Sex.parse(args.sex),
            weight_kg=args.weight_kg, contact=args.contact,
        )
        store.add_donor(donor, actor=args.actor)
        log.info("donor.registered", donor_id=donor.donor_id, actor=args.actor)
        registered = f"registered donor {donor.donor_id} ({donor.blood_group.value})"
        emit_record(args, "donor", donor, registered, out)
        return 0
    if args.donor_command == "list":
        group = BloodGroup.parse(args.blood_group) if args.blood_group else None
        donors = store.list_donors(blood_group=group, limit=args.limit, offset=args.offset)
        emit_records(args, "donors", donors, _donor_line, "no donors registered", out=out)
        return 0
    if args.donor_command == "show":
        donor = store.get_donor(args.donor_id)
        emit_record(args, "donor", donor, _donor_line(donor), out)
        return 0
    # assess
    donor = store.get_donor(args.donor_id)
    on = parse_date(args.on, "on") if args.on else date.today()
    result = evaluate_eligibility(
        donor, on=on, haemoglobin_g_l=args.haemoglobin, for_platelets=args.platelets
    )
    return emit_eligibility(args, donor.donor_id, on, result, out=out)


AREA = DbArea("donor", register, run)
