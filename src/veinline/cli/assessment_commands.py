"""Assessment and deferral subcommands under ``donation``.

Kept beside donation_cli so neither module grows past readable size;
donation_cli owns the ``donation`` command and delegates these
subcommands here.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import date
from typing import TextIO

from veinline.assessment_store import (
    lift_deferral,
    list_assessments,
    list_deferrals,
    record_assessment,
    record_deferral,
)
from veinline.cli.common import emit, iso_or_none
from veinline.cli.shared import add_page_arguments, emit_listing
from veinline.deferrals import DeferralKind, DonorAssessment, DonorDeferral
from veinline.donations import DonationKind
from veinline.repository import render_values
from veinline.store import Store
from veinline.timeutil import parse_date


def _assessment_payload(assessment: DonorAssessment) -> dict[str, object]:
    return render_values(assessment)


def _deferral_payload(deferral: DonorDeferral) -> dict[str, object]:
    return render_values(deferral, active_today=deferral.is_active_on(date.today()))


def register_assessment_commands(
    donation_sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    assess = donation_sub.add_parser("assess", help="record an eligibility assessment")
    assess.add_argument("donor_id")
    assess.add_argument("--id", required=True, help="unique assessment identifier")
    assess.add_argument("--on", default=None, help="assessment date, YYYY-MM-DD")
    assess.add_argument("--kind", default="whole_blood", help="whole_blood or platelets")
    assess.add_argument("--haemoglobin", type=int, default=None, help="haemoglobin in g/L")
    assessments = donation_sub.add_parser("assessments", help="list a donor's assessments")
    assessments.add_argument("donor_id")
    add_page_arguments(assessments)
    defer = donation_sub.add_parser("defer", help="record a donor deferral")
    defer.add_argument("donor_id")
    defer.add_argument("--id", required=True, help="unique deferral identifier")
    defer.add_argument("--kind", required=True, help="temporary or permanent")
    defer.add_argument("--until", default=None, help="deferred-until date, YYYY-MM-DD")
    defer.add_argument("--reason", required=True)
    defer.add_argument("--on", default=None, help="recorded date, YYYY-MM-DD")
    lift = donation_sub.add_parser("lift-deferral", help="lift an active temporary deferral")
    lift.add_argument("deferral_id")
    lift.add_argument("--on", default=None, help="lift date, YYYY-MM-DD")
    deferrals = donation_sub.add_parser("deferrals", help="list a donor's deferrals")
    deferrals.add_argument("donor_id")
    add_page_arguments(deferrals)


def _assess(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = parse_date(args.on, "on") if args.on else date.today()
    kind = DonationKind.parse(args.kind)
    outcome = record_assessment(
        store, args.id, args.donor_id, on, kind, haemoglobin_g_l=args.haemoglobin, actor=args.actor
    )
    result = outcome.eligibility
    payload: dict[str, object] = {
        "assessment_id": outcome.assessment_id,
        "donor_id": args.donor_id,
        "on": on.isoformat(),
        "donation_kind": args.kind,
        "eligible": result.eligible,
        "reason_codes": list(result.reason_codes),
        "reassess_on": iso_or_none(result.reassess_on),
        "notes": list(result.notes),
        "deferral_id": outcome.deferral_id,
    }
    if result.eligible:
        text = f"{args.donor_id} is eligible to donate on {on.isoformat()}"
    else:
        text = f"{args.donor_id} is not eligible on {on.isoformat()}: " + ", ".join(
            result.reason_codes
        )
        if result.reassess_on:
            text += f" (reassess on {result.reassess_on.isoformat()})"
    emit(args, payload, text, out)
    return 0 if result.eligible else 1


def _assessments(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    records = list_assessments(store, args.donor_id, args.limit, args.offset)
    lines = [
        f"{item.assessment_id}\t{item.assessed_on.isoformat()}\t{item.donation_kind.value}"
        f"\t{'eligible' if item.eligible else ','.join(item.reason_codes)}"
        for item in records
    ]
    entries = [_assessment_payload(item) for item in records]
    emit_listing(args, "assessments", entries, lines, "no assessments recorded", out=out)
    return 0


def _defer(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    recorded_on = parse_date(args.on, "on") if args.on else date.today()
    until = parse_date(args.until, "until") if args.until else None
    deferral = DonorDeferral(
        args.id,
        args.donor_id,
        DeferralKind.parse(args.kind),
        args.reason,
        recorded_on,
        args.actor,
        deferred_until=until,
    )
    recorded = record_deferral(store, deferral, actor=args.actor)
    emit(
        args,
        {"deferral": _deferral_payload(recorded)},
        f"{recorded.deferral_id}\t{recorded.donor_id}\t{recorded.kind.value}",
        out,
    )
    return 0


def _lift(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = parse_date(args.on, "on") if args.on else date.today()
    lifted = lift_deferral(store, args.deferral_id, on=on, actor=args.actor)
    emit(
        args,
        {"deferral": _deferral_payload(lifted)},
        f"{lifted.deferral_id}\tlifted on {iso_or_none(lifted.lifted_on)}",
        out,
    )
    return 0


def _deferrals(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    records = list_deferrals(store, args.donor_id, args.limit, args.offset)
    lines = [
        f"{item.deferral_id}\t{item.kind.value}\t{iso_or_none(item.deferred_until) or '-'}"
        f"\t{item.reason}"
        for item in records
    ]
    entries = [_deferral_payload(item) for item in records]
    emit_listing(args, "deferrals", entries, lines, "no deferrals recorded", out=out)
    return 0


ASSESSMENT_COMMANDS: dict[str, Callable[[argparse.Namespace, Store, TextIO], int]] = {
    "assess": _assess,
    "assessments": _assessments,
    "defer": _defer,
    "lift-deferral": _lift,
    "deferrals": _deferrals,
}
