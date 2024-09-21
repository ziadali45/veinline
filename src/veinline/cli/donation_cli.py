"""Donation commands: collect, lifecycle, assessment, and deferral.

Exit codes follow the service contract: 0 answered, 1 negative
answer (ineligible assessment, label check mismatch), 2 unusable
input (including a malformed label).
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.assessment_commands import ASSESSMENT_COMMANDS, register_assessment_commands
from veinline.cli.common import (
    DATETIME_HELP,
    DbArea,
    SubParsers,
    add_notes_argument,
    add_page_arguments,
    emit,
    emit_listing,
    iso_or_none,
    log,
    moment_or_now,
)
from veinline.donation_reports import collection_totals, donor_history
from veinline.donation_store import (
    collect_donation,
    get_donation,
    list_donations,
    transition_donation,
)
from veinline.donations import Donation, DonationStatus, DonationType
from veinline.labels import format_label, parse_label
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import format_datetime, parse_date

_LIFECYCLE = {
    "quarantine": DonationStatus.QUARANTINED,
    "release": DonationStatus.RELEASED,
    "discard": DonationStatus.DISCARDED,
}


def donation_payload(donation: Donation) -> dict[str, object]:
    return render_values(
        donation,
        volume_class=donation.volume_class.value,
        suitable_for_components=donation.suitable_for_components,
        label=donation.label,
    )


def _donation_line(donation: Donation) -> str:
    return (
        f"{donation.donation_id}\t{donation.donor_id}\t{donation.donation_type.value}"
        f"\t{donation.status.value}\t{donation.volume_ml}ml\t{donation.label}"
    )


def register(sub: SubParsers) -> None:
    donation = sub.add_parser("donation", help="donations, assessment, and deferral")
    donation_sub = donation.add_subparsers(dest="donation_command", required=True)
    collect = donation_sub.add_parser("collect", help="collect a donation from a donor")
    collect.add_argument("--id", required=True, help="unique donation identifier (bag label id)")
    collect.add_argument("--donor", required=True, help="donor identifier")
    collect.add_argument(
        "--type",
        required=True,
        help="whole_blood, platelet_apheresis, plasma_apheresis, or double_red_cells",
    )
    collect.add_argument("--volume-ml", type=int, required=True)
    collect.add_argument("--haemoglobin", type=int, required=True, help="haemoglobin in g/L")
    collect.add_argument("--collected-at", default=None, help=DATETIME_HELP)
    collect.add_argument("--session", default=None, help="open session identifier")
    add_notes_argument(collect)
    donation_show = donation_sub.add_parser("show", help="show one donation")
    donation_show.add_argument("donation_id")
    donation_listing = donation_sub.add_parser("list", help="list donations")
    donation_listing.add_argument("--donor", default=None)
    donation_listing.add_argument("--session", default=None)
    donation_status_help = "collected, quarantined, released, or discarded"
    donation_listing.add_argument("--status", default=None, help=donation_status_help)
    donation_listing.add_argument("--type", default=None)
    for flag, dest, bound in (("--from", "date_from", "earliest"), ("--to", "date_to", "latest")):
        donation_bound_help = f"{bound} date, YYYY-MM-DD"
        donation_listing.add_argument(flag, dest=dest, default=None, help=donation_bound_help)
    add_page_arguments(donation_listing)
    for name in _LIFECYCLE:
        lifecycle_parser = donation_sub.add_parser(name, help=f"{name} a donation")
        lifecycle_parser.add_argument("donation_id")
        if name == "discard":
            lifecycle_parser.add_argument("--reason", default="", help="discard reason (required)")
    donation_history = donation_sub.add_parser("history", help="donation history for a donor")
    donation_history.add_argument("donor_id")
    donation_totals = donation_sub.add_parser("totals", help="collection totals by type and status")
    for flag, dest, bound in (("--from", "date_from", "start"), ("--to", "date_to", "end")):
        totals_bound_help = f"{bound} date, YYYY-MM-DD"
        donation_totals.add_argument(flag, dest=dest, required=True, help=totals_bound_help)
    donation_totals.add_argument("--type", default=None)
    donation_totals.add_argument("--status", default=None)
    label_check = donation_sub.add_parser("label-check", help="validate a bag label")
    label_check.add_argument("label", help="label of the form <donation_id>-<check>")
    register_assessment_commands(donation_sub)


def _run_collect(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    collected = collect_donation(
        store,
        args.id,
        args.donor,
        DonationType.parse(args.type),
        moment_or_now(args.collected_at, "collected-at"),
        volume_ml=args.volume_ml,
        haemoglobin_g_l=args.haemoglobin,
        actor=args.actor,
        session_id=args.session,
        notes=args.notes,
    )
    log.info("donation.collected", donation_id=collected.donation_id, actor=args.actor)
    emit(args, {"donation": donation_payload(collected)}, _donation_line(collected), out)
    return 0


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    command: str = args.donation_command
    if command == "collect":
        return _run_collect(args, store, out)
    if command in ASSESSMENT_COMMANDS:
        return ASSESSMENT_COMMANDS[command](args, store, out)
    result = 0
    if command == "show":
        found = get_donation(store, args.donation_id)
        emit(args, {"donation": donation_payload(found)}, _donation_line(found), out)
    elif command == "list":
        status = DonationStatus.parse(args.status) if args.status else None
        donation_type = DonationType.parse(args.type) if args.type else None
        date_from = parse_date(args.date_from, "from") if args.date_from else None
        date_to = parse_date(args.date_to, "to") if args.date_to else None
        donations = list_donations(
            store,
            args.donor,
            args.session,
            status,
            donation_type,
            date_from=date_from,
            date_to=date_to,
            limit=args.limit,
            offset=args.offset,
        )
        entries = [donation_payload(item) for item in donations]
        lines = [_donation_line(item) for item in donations]
        emit_listing(args, "donations", entries, lines, "no donations found", out=out)
    elif command in _LIFECYCLE:
        reason = getattr(args, "reason", "")
        moved = transition_donation(
            store, args.donation_id, _LIFECYCLE[command], actor=args.actor, reason=reason
        )
        emit(args, {"donation": donation_payload(moved)}, _donation_line(moved), out)
    elif command == "history":
        history = donor_history(store, args.donor_id)
        payload = {
            "donor_id": history.donor_id,
            "total_donations": history.total_donations,
            "by_type": history.by_type,
            "by_status": history.by_status,
            "total_volume_ml": history.total_volume_ml,
            "last_donation_at": (
                format_datetime(history.last_donation_at) if history.last_donation_at else None
            ),
            "last_whole_blood_on": iso_or_none(history.last_whole_blood_on),
            "last_platelet_on": iso_or_none(history.last_platelet_on),
        }
        text = (
            f"{history.donor_id}\t{history.total_donations} donations"
            f"\t{history.total_volume_ml}ml total"
        )
        emit(args, payload, text, out)
    elif command == "totals":
        donation_type = DonationType.parse(args.type) if args.type else None
        status = DonationStatus.parse(args.status) if args.status else None
        rows = collection_totals(
            store,
            parse_date(args.date_from, "from"),
            parse_date(args.date_to, "to"),
            donation_type,
            status,
        )
        entries = [
            {
                "donation_type": row.donation_type.value,
                "status": row.status.value,
                "donations": row.donations,
                "volume_ml": row.volume_ml,
            }
            for row in rows
        ]
        lines = [
            f"{row.donation_type.value}\t{row.status.value}\t{row.donations}\t{row.volume_ml}ml"
            for row in rows
        ]
        totals: dict[str, object] = {
            "totals": entries,
            "total_donations": sum(row.donations for row in rows),
            "total_volume_ml": sum(row.volume_ml for row in rows),
        }
        emit(args, totals, "\n".join(lines) or "no donations in range", out)
    elif command == "label-check":
        parsed = parse_label(args.label)  # malformed input exits 2 via the error handler
        payload = {
            "label": args.label.strip(),
            "donation_id": parsed.donation_id,
            "valid": parsed.is_valid,
            "expected_label": format_label(parsed.donation_id),
        }
        verdict = "valid" if parsed.is_valid else "invalid: check characters do not match"
        emit(args, payload, f"{args.label.strip()}: {verdict}", out)
        result = 0 if parsed.is_valid else 1
    return result


AREA = DbArea("donation", register, run)
