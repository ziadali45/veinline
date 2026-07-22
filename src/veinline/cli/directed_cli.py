"""Directed donation commands: request, record, standing, list.

``request`` opens a patient's directed request, ``record`` records
one directed donation and answers its assessment (exit 1 when the
donation is not accepted for the patient), and ``standing`` re-judges
every recorded donation live. A confidential exclusion is reported
to the operator as a reason code and never written into audit detail
or announced beyond the service. Bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import directed as dd
from veinline.blood import BloodGroup, ComponentType
from veinline.cli import common as cli
from veinline.directed_store import DirectedStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date

_RELATIONSHIPS = ", ".join(item.value for item in dd.Relationship)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "directed", "directed donation requests")
    request = commands.add_parser("request", help="open a directed request")
    request.add_argument("request_id")
    cli.add_patient_ref_argument(request)
    request.add_argument("--patient-group", required=True, help="O-, O+, A-, A+, B-, B+, AB-, AB+")
    cli.add_component_type_argument(request, required=True)
    request.add_argument("--units", type=int, required=True,
                         help=f"units requested, 1..{dd.MAX_UNITS_PER_REQUEST}")
    request.add_argument("--needed-by", required=True, help="date needed, YYYY-MM-DD")
    cli.add_mutation_arguments(request)
    record = commands.add_parser(
        "record", help="record a directed donation; exit 1 when not accepted")
    record.add_argument("donation_id")
    record.add_argument("--request", required=True, help="request identifier")
    record.add_argument("--donor", required=True, help="registered donor identifier")
    record.add_argument("--donor-group", required=True, help="donor blood group")
    record.add_argument("--relationship", required=True, help=_RELATIONSHIPS)
    record.add_argument("--donated-on", required=True, help="donation date, YYYY-MM-DD")
    record.add_argument("--confidential-exclusion", action="store_true",
                        help="donor confidentially excludes this unit")
    record.add_argument("--irradiated", action="store_true",
                        help="component has been irradiated")
    cli.add_mutation_arguments(record)
    standing = commands.add_parser(
        "standing", help="judge recorded donations; exit 1 while any is unusable")
    standing.add_argument("request_id")
    listing = commands.add_parser("list", help="list directed requests")
    listing.add_argument("--status", default=None,
                         help="open, fulfilled, cancelled, or expired")
    cli.add_page_arguments(listing)


def _request(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    request = dd.DirectedRequest(
        request_id=args.request_id, patient_ref=args.ref,
        patient_group=BloodGroup.parse(args.patient_group),
        component_type=ComponentType.parse(args.component_type),
        units_requested=args.units,
        needed_by=parse_date(args.needed_by, "needed_by"),
        requested_on=at.date(), actor=args.actor, notes=args.notes)
    stored = DirectedStore(store).open_request(request, at=at, actor=args.actor)
    text = (f"{stored.request_id}\t{stored.patient_ref}"
            f"\t{stored.patient_group.value} {stored.component_type.value}"
            f"\tunits {stored.units_requested}"
            f"\tneeded by {stored.needed_by.isoformat()}\t{stored.status.value}")
    return cli.emit(args, {"request": render_values(stored)}, text, out)


def _assessment_payload(judged: dd.DonationAssessment) -> dict[str, object]:
    return {"accepted": judged.accepted,
            "irradiation_required": judged.irradiation_required,
            "usable_for_patient": judged.usable_for_patient,
            "reason_codes": list(judged.reason_codes)}


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    donation = dd.DirectedDonation(
        donation_id=args.donation_id, request_id=args.request,
        donor_id=args.donor, donor_group=BloodGroup.parse(args.donor_group),
        relationship=dd.Relationship.parse(args.relationship),
        donated_on=parse_date(args.donated_on, "donated_on"),
        confidential_exclusion=args.confidential_exclusion,
        irradiated=args.irradiated, actor=args.actor, notes=args.notes)
    judged = DirectedStore(store).record(
        donation, at=cli.at_moment(args), actor=args.actor)
    text = (f"{donation.donation_id}\trequest {donation.request_id}"
            f"\tdonor {donation.donor_id}\taccepted {judged.accepted}"
            f"\tirradiation required {judged.irradiation_required}"
            f"\treasons {','.join(judged.reason_codes) or '-'}")
    cli.emit(args, {"donation": render_values(donation),
                    "assessment": _assessment_payload(judged)}, text, out)
    return 0 if judged.accepted else 1


def _standing(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = DirectedStore(store)
    request = area.get_request(args.request_id)
    donations = area.donations(args.request_id)
    judged = area.assessment(args.request_id)
    usable = sum(item.usable_for_patient for item in judged)
    payload: dict[str, object] = {
        "request": render_values(request), "usable": usable,
        "units_requested": request.units_requested,
        "donations": [{**render_values(donation),
                       "assessment": _assessment_payload(assessment)}
                      for donation, assessment in zip(donations, judged, strict=True)],
    }
    text = (f"{request.request_id}\tusable {usable} of {request.units_requested}"
            f"\tneeded by {request.needed_by.isoformat()}\t{request.status.value}")
    return cli.emit_verdict(args, payload, text, out, ok=not (usable < request.units_requested))


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    requests = DirectedStore(store).list_requests(
        status=cli.parse_or_none(dd.RequestStatus, args.status),
        **cli.page_kwargs(args))
    lines = [f"{item.request_id}\t{item.patient_ref}"
             f"\t{item.patient_group.value} {item.component_type.value}"
             f"\tunits {item.units_requested}\t{item.status.value}"
             for item in requests]
    return cli.emit_listing(args, "requests",
                            [render_values(item) for item in requests],
                            lines, "no requests", out=out)


AREA = cli.DbArea("directed", register, cli.area_run(
    {"request": _request, "record": _record, "standing": _standing,
     "list": _list}, "directed_command"))
