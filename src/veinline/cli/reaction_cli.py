"""Donor reaction commands: record, list, resolve, chase follow-ups."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import emit, log, require_store
from veinline.cli.shared import DATETIME_HELP, add_page_arguments, emit_listing
from veinline.reaction_store import (
    list_reactions,
    open_follow_ups,
    record_reaction,
    resolve_reaction,
)
from veinline.reactions import DonorReaction, ReactionSeverity, ReactionType
from veinline.repository import render_values
from veinline.store import Store
from veinline.timeutil import format_datetime, parse_datetime, utc_now

COMMAND = "reaction"
NEEDS_DB = True


def reaction_payload(reaction: DonorReaction) -> dict[str, object]:
    return render_values(
        reaction,
        needs_follow_up=reaction.needs_follow_up,
        follow_up_due_at=format_datetime(reaction.follow_up_due_at()),
    )


def _reaction_line(reaction: DonorReaction) -> str:
    state = "resolved" if reaction.is_resolved else "open"
    return (
        f"{reaction.reaction_id}\t{reaction.donor_id}\t{reaction.reaction_type.value}"
        f"\t{reaction.severity.value}\t{state}"
    )


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    reaction = sub.add_parser(COMMAND, help="adverse donor reactions")
    reaction_sub = reaction.add_subparsers(dest="reaction_command", required=True)
    add = reaction_sub.add_parser("add", help="record a donor reaction")
    add.add_argument("--id", required=True, help="unique reaction identifier")
    add.add_argument("--donor", required=True, help="donor identifier")
    add.add_argument("--donation", default=None, help="donation identifier, if linked")
    add.add_argument(
        "--type",
        required=True,
        help="vasovagal, haematoma, citrate_reaction, nerve_injury, allergic, or other",
    )
    add.add_argument("--severity", required=True, help="mild, moderate, or severe")
    add.add_argument("--occurred-at", required=True, help=DATETIME_HELP)
    add.add_argument("--symptoms", required=True)
    add.add_argument("--treatment", default="")
    add.add_argument("--follow-up", action="store_true", help="follow-up contact required")
    add.add_argument("--follow-up-notes", default="")
    listing = reaction_sub.add_parser("list", help="list donor reactions")
    listing.add_argument("--donor", default=None)
    listing.add_argument("--donation", default=None)
    add_page_arguments(listing)
    resolve = reaction_sub.add_parser("resolve", help="mark a reaction resolved")
    resolve.add_argument("reaction_id")
    resolve.add_argument("--resolved-at", default=None, help=DATETIME_HELP)
    resolve.add_argument("--follow-up-notes", default="")
    follow_ups = reaction_sub.add_parser("follow-ups", help="open follow-up list")
    follow_ups.add_argument("--limit", type=int, default=100)


def run(args: argparse.Namespace, store_or_none: Store | None, out: TextIO) -> int:
    store = require_store(store_or_none)
    if args.reaction_command == "add":
        reaction = DonorReaction(
            args.id,
            args.donor,
            ReactionType.parse(args.type),
            ReactionSeverity.parse(args.severity),
            parse_datetime(args.occurred_at, "occurred-at"),
            args.symptoms,
            donation_id=args.donation,
            treatment=args.treatment,
            follow_up_required=args.follow_up,
            follow_up_notes=args.follow_up_notes,
        )
        recorded = record_reaction(store, reaction, actor=args.actor)
        log.info("reaction.recorded", reaction_id=recorded.reaction_id, actor=args.actor)
        emit(args, {"reaction": reaction_payload(recorded)}, _reaction_line(recorded), out)
        return 0
    if args.reaction_command == "list":
        reactions = list_reactions(store, args.donor, args.donation, args.limit, args.offset)
        entries = [reaction_payload(item) for item in reactions]
        lines = [_reaction_line(item) for item in reactions]
        emit_listing(args, "reactions", entries, lines, "no reactions found", out=out)
        return 0
    if args.reaction_command == "resolve":
        resolved_at = (
            parse_datetime(args.resolved_at, "resolved-at") if args.resolved_at else utc_now()
        )
        resolved = resolve_reaction(
            store,
            args.reaction_id,
            resolved_at=resolved_at,
            actor=args.actor,
            follow_up_notes=args.follow_up_notes,
        )
        emit(args, {"reaction": reaction_payload(resolved)}, _reaction_line(resolved), out)
        return 0
    # follow-ups: overdue items make this a negative answer (exit 1).
    now = utc_now()
    pending = open_follow_ups(store, limit=args.limit)
    payloads = []
    for item in pending:
        entry = reaction_payload(item)
        entry["follow_up_due"] = item.is_follow_up_due(now)
        payloads.append(entry)
    overdue = sum(1 for item in pending if item.is_follow_up_due(now))
    lines = [_reaction_line(item) for item in pending] or ["no open follow-ups"]
    emit(
        args,
        {"follow_ups": payloads, "count": len(pending), "overdue": overdue},
        "\n".join(lines),
        out,
    )
    return 1 if overdue else 0
