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
from fractions import Fraction
from typing import TYPE_CHECKING, TextIO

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
    add = commands.add_parser("campaign-add", help="create a draft campaign")
    add.add_argument("--id", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--component-type", required=True)
    add.add_argument("--blood-group", default=None, help="exact target group; omit for any")
    add.add_argument("--antigen", action="append", default=[],
                     help="antigen invitees must be negative for; repeat per antigen")
    add.add_argument("--starts-on", required=True, help="first campaign date, YYYY-MM-DD")
    add.add_argument("--ends-on", required=True, help="last campaign date, YYYY-MM-DD")
    add.add_argument("--goal-units", type=int, required=True)
    add_notes_argument(add)
    status = commands.add_parser("campaign-status", help="activate, complete, or cancel")
    status.add_argument("campaign_id")
    status.add_argument("--status", required=True, help="active, completed, or cancelled")
    campaigns = commands.add_parser("campaigns", help="list campaigns")
    campaigns.add_argument("--status", default=None)
    add_page_arguments(campaigns)
    candidates = commands.add_parser("candidates", help="preview recruitable donors")
    candidates.add_argument("campaign_id")
    candidates.add_argument("--on", default=None, help="assessment date, YYYY-MM-DD")
    candidates.add_argument("--channel", default=None, help="default contact channel")
    add_page_arguments(candidates)
    invite = commands.add_parser("invite", help="invite one donor or a selected pool")
    invite.add_argument("campaign_id")
    invite.add_argument("donor_id", nargs="?", default=None)
    invite.add_argument("--select", type=int, default=None,
                        help="invite this many selected candidates instead of one donor")
    invite.add_argument("--channel", default=None)
    invite.add_argument("--on", default=None, help="eligibility assessment date, YYYY-MM-DD")
    add_at_argument(invite)
    add_notes_argument(invite)
    invitations = commands.add_parser("invitations", help="list invitations")
    invitations.add_argument("--campaign", default=None)
    invitations.add_argument("--donor", default=None)
    invitations.add_argument("--status", default=None)
    add_page_arguments(invitations)
    respond = commands.add_parser("respond", help="record a donor's answer")
    respond.add_argument("campaign_id")
    respond.add_argument("donor_id")
    respond.add_argument("--status", required=True,
                         help="responded, booked, donated, declined, or no_response")
    add_at_argument(respond)
    progress = commands.add_parser("progress", help="campaign funnel vs goal; exit 1 short")
    progress.add_argument("campaign_id")
    for verb, help_text in (("opt-out", "stop all recruitment contact for a donor"),
                            ("opt-in", "allow recruitment contact again")):
        parser = commands.add_parser(verb, help=help_text)
        parser.add_argument("donor_id")
        if verb == "opt-in":
            parser.add_argument("--channel", default=None, help="preferred contact channel")
        add_at_argument(parser)
        add_notes_argument(parser)


def _channel(text: str | None) -> ContactChannel | None:
    return ContactChannel.parse(text) if text else None


def _campaign_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    campaign = RecruitmentStore(store).add_campaign(Campaign(
        campaign_id=args.id, name=args.name,
        component_type=ComponentType.parse(args.component_type),
        blood_group=BloodGroup.parse(args.blood_group) if args.blood_group else None,
        required_antigens=tuple(args.antigen),
        starts_on=parse_date(args.starts_on, "starts-on"),
        ends_on=parse_date(args.ends_on, "ends-on"),
        goal_units=args.goal_units, notes=args.notes), actor=args.actor)
    log.info("campaign.added", campaign_id=campaign.campaign_id, actor=args.actor)
    emit_record(args, "campaign", campaign, _campaign_line(campaign), out)
    return 0


def _campaign_status(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    campaign = RecruitmentStore(store).transition_campaign(
        args.campaign_id, CampaignStatus.parse(args.status), actor=args.actor)
    emit_record(args, "campaign", campaign, _campaign_line(campaign), out)
    return 0


def _campaigns(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = CampaignStatus.parse(args.status) if args.status else None
    found = RecruitmentStore(store).list_campaigns(status=status, limit=args.limit,
                                                   offset=args.offset)
    emit_records(args, "campaigns", found, _campaign_line, "no campaigns", out=out)
    return 0


def _candidates(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    found = RecruitmentStore(store).select_candidates(
        args.campaign_id, on=parse_date_or_none(args.on, "on"), channel=_channel(args.channel),
        limit=args.limit, offset=args.offset)
    emit_records(args, "candidates", found, _candidate_line, "no recruitable donors", out=out)
    return 0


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


def _invitations(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = InvitationStatus.parse(args.status) if args.status else None
    found = RecruitmentStore(store).list_invitations(
        campaign_id=args.campaign, donor_id=args.donor, status=status,
        limit=args.limit, offset=args.offset)
    emit_records(args, "invitations", found, _invitation_line, "no invitations", out=out)
    return 0


def _respond(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    invitation = RecruitmentStore(store).respond(
        args.campaign_id, args.donor_id, InvitationStatus.parse(args.status),
        actor=args.actor, at=at_moment(args))
    emit_record(args, "invitation", invitation, _invitation_line(invitation), out)
    return 0


def _progress_payload(progress: CampaignProgress) -> dict[str, object]:
    return {
        "campaign_id": progress.campaign_id, "goal_units": progress.goal_units,
        "invited": progress.invited, "responded": progress.responded,
        "booked": progress.booked, "donated": progress.donated,
        "declined": progress.declined, "no_response": progress.no_response,
        "response_rate": _rate(progress.response_rate),
        "booking_rate": _rate(progress.booking_rate),
        "donation_rate": _rate(progress.donation_rate),
        "goal_fraction": _rate(progress.goal_fraction),
        "shortfall": progress.shortfall, "goal_met": progress.goal_met,
    }


def _progress(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    progress = RecruitmentStore(store).progress(args.campaign_id)
    rates = (f"response {progress.response_rate or 'n/a'}"
             f"\tbooking {progress.booking_rate or 'n/a'}"
             f"\tdonation {progress.donation_rate or 'n/a'}")
    text = (f"{progress.campaign_id}\tinvited {progress.invited}"
            f"\tresponded {progress.responded}\tbooked {progress.booked}"
            f"\tdonated {progress.donated}/{progress.goal_units}"
            f"\tdeclined {progress.declined}\tno response {progress.no_response}"
            f"\t{rates}\tgoal {progress.goal_fraction}")
    emit(args, {"progress": _progress_payload(progress)}, text, out)
    return 0 if progress.goal_met else 1


def _opt_out(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    preference = RecruitmentStore(store).opt_out(
        args.donor_id, actor=args.actor, at=at_moment(args), notes=args.notes)
    emit_record(args, "preference", preference, _preference_line(preference), out)
    return 0


def _opt_in(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    preference = RecruitmentStore(store).opt_in(
        args.donor_id, actor=args.actor, at=at_moment(args), channel=_channel(args.channel),
        notes=args.notes)
    emit_record(args, "preference", preference, _preference_line(preference), out)
    return 0


_HANDLERS: dict[str, Handler] = {
    "campaign-add": _campaign_add, "campaign-status": _campaign_status,
    "campaigns": _campaigns, "candidates": _candidates, "invite": _invite,
    "invitations": _invitations, "respond": _respond, "progress": _progress,
    "opt-out": _opt_out, "opt-in": _opt_in,
}

run = area_run(_HANDLERS, "recruitment_command")
AREA = DbArea("recruitment", register, run)
