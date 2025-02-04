"""Donor recruitment commands: campaigns, invitations, preferences.

``progress`` exits 1 with its payload while donated units fall short
of the goal, and a ``--select`` invitation round exits 1 when the
recruitable pool is smaller than requested. Inviting an opted-out
donor refuses with ``donor_opted_out`` (exit 1); unusable input exits
2 through the shared typed errors. Conversion rates are exact
fractions in text and JSON, never floats.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from fractions import Fraction
from typing import TYPE_CHECKING, TextIO, TypeVar

from veinline.blood import BloodGroup, ComponentType
from veinline.cli.common import (
    DbArea,
    Handler,
    SubParsers,
    add_at_argument,
    add_notes_argument,
    add_page_arguments,
    area_run,
    at_moment,
    emit,
    emit_record,
    emit_records,
    log,
)
from veinline.failures import reject
from veinline.records import render_values
from veinline.recruitment import (
    Campaign,
    CampaignProgress,
    CampaignStatus,
    ContactChannel,
    ContactPreference,
    Invitation,
    InvitationStatus,
    RecruitmentCandidate,
)
from veinline.recruitment_store import RecruitmentStore
from veinline.timeutil import parse_date, parse_date_or_none

if TYPE_CHECKING:
    from veinline.store import Store


def _campaign_line(campaign: Campaign) -> str:
    group = campaign.blood_group.value if campaign.blood_group else "any"
    antigens = ",".join(campaign.required_antigens) or "-"
    return (f"{campaign.campaign_id}\t{campaign.name}\t{campaign.status.value}"
            f"\t{campaign.component_type.value} {group} negative {antigens}"
            f"\t{campaign.starts_on}..{campaign.ends_on}\tgoal {campaign.goal_units}")


def _invitation_line(invitation: Invitation) -> str:
    answered = invitation.responded_at.isoformat() if invitation.responded_at else "-"
    return (f"{invitation.campaign_id}\t{invitation.donor_id}\t{invitation.status.value}"
            f"\tvia {invitation.channel.value}\tinvited {invitation.invited_at.isoformat()}"
            f"\tresponded {answered}")


def _candidate_line(candidate: RecruitmentCandidate) -> str:
    last = candidate.last_donation_on.isoformat() if candidate.last_donation_on else "never"
    return (f"{candidate.donor_id}\t{candidate.blood_group.value}"
            f"\tvia {candidate.channel.value}\tlast donation {last}")


def _preference_line(preference: ContactPreference) -> str:
    state = "opted out" if preference.opted_out else "opted in"
    channel = preference.preferred_channel.value if preference.preferred_channel else "any"
    return f"{preference.donor_id}\t{state}\tpreferred channel {channel}"


def _rate(value: Fraction | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {"fraction": str(value), "numerator": value.numerator,
            "denominator": value.denominator}


def register(sub: SubParsers) -> None:
    commands = sub.add_parser(
        "recruitment", help="donor recruitment campaigns and invitations"
    ).add_subparsers(dest="recruitment_command", required=True)
    def command(name: str, help_text: str, *positionals: str) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text)
        for positional in positionals:
            parser.add_argument(positional)
        return parser

    def optional(parser: argparse.ArgumentParser, flag: str, help_text: str) -> None:
        parser.add_argument(flag, default=None, help=help_text)

    add = command("campaign-add", "create a draft campaign")
    for flag in ("--id", "--name", "--component-type"):
        add.add_argument(flag, required=True)
    add.add_argument("--blood-group", default=None, help="exact target group; omit for any")
    add.add_argument("--antigen", action="append", default=[],
                     help="antigen invitees must be negative for; repeat per antigen")
    for flag in ("--starts-on", "--ends-on"):
        add.add_argument(flag, required=True, help="campaign date, YYYY-MM-DD")
    add.add_argument("--goal-units", type=int, required=True)
    add_notes_argument(add)
    status = command("campaign-status", "activate, complete, or cancel", "campaign_id")
    status.add_argument("--status", required=True, help="active, completed, or cancelled")
    campaigns = command("campaigns", "list campaigns")
    campaigns.add_argument("--status", default=None)
    add_page_arguments(campaigns)
    candidates = command("candidates", "preview recruitable donors", "campaign_id")
    optional(candidates, "--on", "assessment date, YYYY-MM-DD")
    optional(candidates, "--channel", "default contact channel")
    add_page_arguments(candidates)
    invite = command("invite", "invite one donor or a selected pool", "campaign_id")
    invite.add_argument("donor_id", nargs="?", default=None)
    invite.add_argument("--select", type=int, default=None,
                        help="invite this many selected candidates instead of one donor")
    optional(invite, "--channel", "contact channel; default is the donor's preference")
    optional(invite, "--on", "eligibility assessment date, YYYY-MM-DD")
    add_at_argument(invite)
    add_notes_argument(invite)
    invitations = command("invitations", "list invitations")
    for flag in ("--campaign", "--donor", "--status"):
        invitations.add_argument(flag, default=None)
    add_page_arguments(invitations)
    respond = command("respond", "record a donor's answer", "campaign_id", "donor_id")
    respond.add_argument("--status", required=True,
                         help="responded, booked, donated, declined, or no_response")
    add_at_argument(respond)
    command("progress", "campaign funnel vs goal; exit 1 short", "campaign_id")
    for verb, help_text in (("opt-out", "stop all recruitment contact for a donor"),
                            ("opt-in", "allow recruitment contact again")):
        parser = command(verb, help_text, "donor_id")
        if verb == "opt-in":
            optional(parser, "--channel", "preferred contact channel")
        add_at_argument(parser)
        add_notes_argument(parser)


def _channel(text: str | None) -> ContactChannel | None:
    return ContactChannel.parse(text) if text else None


RecordT = TypeVar("RecordT")


def _record(key: str, line: Callable[[RecordT], str],
            produce: Callable[[argparse.Namespace, Store], RecordT]) -> Handler:
    """Handler emitting the one record ``produce`` returns, exit 0."""

    def handler(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        record = produce(args, store)
        emit_record(args, key, record, line(record), out)
        return 0

    return handler


def _listing(key: str, line: Callable[[RecordT], str], empty: str,
             produce: Callable[[argparse.Namespace, Store], Sequence[RecordT]]) -> Handler:
    """Handler emitting the records ``produce`` returns, exit 0."""

    def handler(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        emit_records(args, key, produce(args, store), line, empty, out=out)
        return 0

    return handler


def _campaign_add(args: argparse.Namespace, store: Store) -> Campaign:
    campaign = RecruitmentStore(store).add_campaign(Campaign(
        campaign_id=args.id, name=args.name,
        component_type=ComponentType.parse(args.component_type),
        blood_group=BloodGroup.parse(args.blood_group) if args.blood_group else None,
        required_antigens=tuple(args.antigen), starts_on=parse_date(args.starts_on, "starts-on"),
        ends_on=parse_date(args.ends_on, "ends-on"), goal_units=args.goal_units,
        notes=args.notes), actor=args.actor)
    log.info("campaign.added", campaign_id=campaign.campaign_id, actor=args.actor)
    return campaign


def _campaign_status(args: argparse.Namespace, store: Store) -> Campaign:
    return RecruitmentStore(store).transition_campaign(
        args.campaign_id, CampaignStatus.parse(args.status), actor=args.actor)


def _campaigns(args: argparse.Namespace, store: Store) -> tuple[Campaign, ...]:
    status = CampaignStatus.parse(args.status) if args.status else None
    return RecruitmentStore(store).list_campaigns(
        status=status, limit=args.limit, offset=args.offset)


def _candidates(args: argparse.Namespace, store: Store) -> tuple[RecruitmentCandidate, ...]:
    return RecruitmentStore(store).select_candidates(
        args.campaign_id, limit=args.limit, offset=args.offset,
        on=parse_date_or_none(args.on, "on"), channel=_channel(args.channel))


def _invite(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    recruitment = RecruitmentStore(store)
    on = parse_date_or_none(args.on, "on")
    if args.select is not None and args.donor_id is not None:
        reject("invite either one donor or --select a pool, not both", "invite_target_ambiguous")
    if args.select is not None:
        invited = recruitment.invite_selected(
            args.campaign_id, args.select, actor=args.actor, at=at_moment(args), on=on,
            channel=_channel(args.channel))
        lines = [_invitation_line(invitation) for invitation in invited]
        payload = {"campaign_id": args.campaign_id, "requested": args.select,
                   "invitations": [render_values(item) for item in invited],
                   "count": len(invited)}
        emit(args, payload, "\n".join(lines) or "no recruitable donors", out)
        return 0 if len(invited) == args.select else 1
    if args.donor_id is None:
        reject("invite needs a donor id or --select count", "invite_target_required")
    invitation = recruitment.invite(
        args.campaign_id, args.donor_id, actor=args.actor, channel=_channel(args.channel),
        at=at_moment(args), on=on, notes=args.notes)
    emit_record(args, "invitation", invitation, _invitation_line(invitation), out)
    return 0


def _invitations(args: argparse.Namespace, store: Store) -> tuple[Invitation, ...]:
    status = InvitationStatus.parse(args.status) if args.status else None
    return RecruitmentStore(store).list_invitations(
        campaign_id=args.campaign, donor_id=args.donor, status=status, limit=args.limit,
        offset=args.offset)


def _respond(args: argparse.Namespace, store: Store) -> Invitation:
    return RecruitmentStore(store).respond(
        args.campaign_id, args.donor_id, InvitationStatus.parse(args.status),
        actor=args.actor, at=at_moment(args))


def _progress_payload(progress: CampaignProgress) -> dict[str, object]:
    payload: dict[str, object] = {
        "campaign_id": progress.campaign_id, "goal_units": progress.goal_units,
        "invited": progress.invited, "responded": progress.responded,
        "booked": progress.booked, "donated": progress.donated,
        "declined": progress.declined, "no_response": progress.no_response,
        "shortfall": progress.shortfall, "goal_met": progress.goal_met,
    }
    for name in ("response_rate", "booking_rate", "donation_rate", "goal_fraction"):
        payload[name] = _rate(getattr(progress, name))
    return payload


def _rate_text(value: Fraction | None) -> str:
    return "n/a" if value is None else str(value)


def _progress(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    progress = RecruitmentStore(store).progress(args.campaign_id)
    rates = (f"response {_rate_text(progress.response_rate)}"
             f"\tbooking {_rate_text(progress.booking_rate)}"
             f"\tdonation {_rate_text(progress.donation_rate)}")
    text = (f"{progress.campaign_id}\tinvited {progress.invited}"
            f"\tresponded {progress.responded}\tbooked {progress.booked}"
            f"\tdonated {progress.donated}/{progress.goal_units}"
            f"\tdeclined {progress.declined}\tno response {progress.no_response}"
            f"\t{rates}\tgoal {progress.goal_fraction}")
    emit(args, {"progress": _progress_payload(progress)}, text, out)
    return 0 if progress.goal_met else 1


def _opt_out(args: argparse.Namespace, store: Store) -> ContactPreference:
    return RecruitmentStore(store).opt_out(
        args.donor_id, actor=args.actor, at=at_moment(args), notes=args.notes)


def _opt_in(args: argparse.Namespace, store: Store) -> ContactPreference:
    return RecruitmentStore(store).opt_in(
        args.donor_id, actor=args.actor, at=at_moment(args), channel=_channel(args.channel),
        notes=args.notes)


_HANDLERS: dict[str, Handler] = {
    "campaign-add": _record("campaign", _campaign_line, _campaign_add),
    "campaign-status": _record("campaign", _campaign_line, _campaign_status),
    "campaigns": _listing("campaigns", _campaign_line, "no campaigns", _campaigns),
    "candidates": _listing("candidates", _candidate_line, "no recruitable donors", _candidates),
    "invite": _invite,
    "invitations": _listing("invitations", _invitation_line, "no invitations", _invitations),
    "respond": _record("invitation", _invitation_line, _respond),
    "progress": _progress,
    "opt-out": _record("preference", _preference_line, _opt_out),
    "opt-in": _record("preference", _preference_line, _opt_in),
}

run = area_run(_HANDLERS, "recruitment_command")
AREA = DbArea("recruitment", register, run)
