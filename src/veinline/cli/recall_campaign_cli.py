"""Targeted donor recall campaign commands: launch, record, summary.

``launch`` freezes a segment rule (exact group, antigen-negative set,
lapsed window), channel mix, target, daily booking capacity, budget,
and stop thresholds; ``record`` adds one day's funnel counts and
actual spend. Both are audited mutations. ``summary`` is a read: one
campaign with its outcomes, or every campaign's standing. Launch
exits 1 when the required usable-per-day pace cannot fit the booking
capacity; record and summary exit 1 while usable units are below
target. The full payload prints either way; bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.blood import BloodGroup
from veinline.cli import common as cli
from veinline.recall_campaigns import (
    CHANNELS,
    CampaignAssessment,
    CampaignOutcome,
    ChannelMix,
    RecallCampaign,
)
from veinline.recall_campaigns_store import RecallCampaignStore, RecordedCampaign
from veinline.records import render_values
from veinline.store import Store

_fraction = cli.decimal_fraction_payload


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "recall-campaign", "targeted donor recall campaigns")
    launch = commands.add_parser(
        "launch", help="launch a campaign; exit 1 if pace exceeds capacity")
    launch.add_argument("--id", required=True, help="unique campaign identifier")
    launch.add_argument("--name", required=True)
    launch.add_argument("--group", required=True, help="exact blood group, e.g. O-")
    launch.add_argument("--antigens", default="",
                        help="comma-separated antigen-negative requirements, e.g. K,Fya")
    launch.add_argument("--lapsed-min-days", type=int, required=True)
    launch.add_argument("--lapsed-max-days", type=int, required=True)
    launch.add_argument("--segment-size", type=int, required=True)
    launch.add_argument("--target-usable", type=int, required=True)
    launch.add_argument("--daily-capacity", type=int, required=True,
                        help="bookings the centre can take per day")
    launch.add_argument("--duration-days", type=int, required=True)
    launch.add_argument("--budget-minor", type=int, required=True)
    launch.add_argument("--min-response-rate", default="1/5",
                        help="stop floor, exact fraction (default 1/5)")
    launch.add_argument("--max-cost-per-usable-minor", type=int, required=True)
    for channel in CHANNELS:
        launch.add_argument(f"--{channel}-contacts", type=int, default=0)
        launch.add_argument(f"--{channel}-cost-minor", type=int, default=0,
                            help=f"minor units per {channel} contact")
    cli.add_mutation_arguments(launch)
    record = commands.add_parser(
        "record", help="record one day's funnel; exit 1 while below target")
    record.add_argument("campaign_id")
    record.add_argument("--id", required=True, help="unique outcome identifier")
    record.add_argument("--day", type=int, required=True, help="campaign day index")
    for flag in ("contacted", "responses", "bookings", "donations", "usable"):
        record.add_argument(f"--{flag}", type=int, required=True)
    record.add_argument("--spend-minor", type=int, required=True)
    cli.add_mutation_arguments(record)
    summary = commands.add_parser(
        "summary", help="campaign standings; exit 1 while below target")
    summary.add_argument("campaign_id", nargs="?", default=None)
    summary.add_argument("--group", default=None, help="only this blood group")
    cli.add_page_arguments(summary)


def _assessment_payload(result: CampaignAssessment) -> dict[str, object]:
    return {
        "days_recorded": result.days_recorded, "elapsed_days": result.elapsed_days,
        "contacted": result.contacted, "responses": result.responses,
        "bookings": result.bookings, "donations": result.donations,
        "usable_units": result.usable_units, "spend_minor": result.spend_minor,
        "response_rate": _fraction(result.response_rate),
        "booking_rate": _fraction(result.booking_rate),
        "donation_rate": _fraction(result.donation_rate),
        "usable_rate": _fraction(result.usable_rate),
        "overall_rate": _fraction(result.overall_rate),
        "target_progress": _fraction(result.target_progress),
        "remaining_units": result.remaining_units,
        "remaining_contacts": result.remaining_contacts,
        "remaining_days": result.remaining_days,
        "required_usable_per_day": _fraction(result.required_usable_per_day),
        "bookings_per_day": _fraction(result.bookings_per_day),
        "capacity_utilisation": _fraction(result.capacity_utilisation),
        "capacity_headroom_per_day": _fraction(result.capacity_headroom_per_day),
        "planned_contacts_per_day": _fraction(result.planned_contacts_per_day),
        "pace_feasible": result.pace_feasible,
        "projected_usable": _fraction(result.projected_usable),
        "contacts_needed_for_target": result.contacts_needed_for_target,
        "days_to_target": result.days_to_target,
        "cost_per_contact_minor": _fraction(result.cost_per_contact_minor),
        "cost_per_response_minor": _fraction(result.cost_per_response_minor),
        "cost_per_booking_minor": _fraction(result.cost_per_booking_minor),
        "cost_per_donation_minor": _fraction(result.cost_per_donation_minor),
        "cost_per_usable_minor": _fraction(result.cost_per_usable_minor),
        "budget_used": _fraction(result.budget_used),
        "budget_remaining_minor": result.budget_remaining_minor,
        "below_target": result.below_target,
        "stop_reasons": list(result.stop_reasons),
        "should_stop": result.should_stop,
    }


def _campaign_payload(item: RecordedCampaign) -> dict[str, object]:
    campaign = item.campaign
    mix = render_values(campaign.mix)
    mix["total_contacts"] = campaign.mix.total_contacts
    mix["planned_cost_minor"] = campaign.mix.planned_cost_minor
    mix["shares"] = {channel: _fraction(campaign.mix.share(channel))
                     for channel in CHANNELS}
    return {"campaign": render_values(
                campaign, mix=mix,
                min_response_rate=_fraction(campaign.min_response_rate)),
            "assessment": _assessment_payload(item.assessment),
            "outcomes": [render_values(outcome) for outcome in item.outcomes]}


def _campaign_text(item: RecordedCampaign) -> str:
    campaign, result = item.campaign, item.assessment
    verdict = "below target" if result.below_target else "target met"
    stop = ",".join(result.stop_reasons) or "-"
    return (f"{campaign.campaign_id}\t{campaign.name}\t{campaign.blood_group.value}"
            f"\tusable {result.usable_units}/{campaign.target_usable_units}"
            f"\tprogress {result.target_progress}\t{verdict}"
            f"\tresponse {result.response_rate}\tcost/usable"
            f" {result.cost_per_usable_minor} minor\tstop {stop}")


def _emit_item(args: argparse.Namespace, item: RecordedCampaign, out: TextIO,
               exit_code: int) -> int:
    """Print one campaign payload; the caller judges the exit code."""
    cli.emit(args, _campaign_payload(item), _campaign_text(item), out)
    return exit_code


def _launch(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    campaign = RecallCampaign(
        campaign_id=args.id, name=args.name, blood_group=BloodGroup.parse(args.group),
        required_antigens=tuple(part.strip() for part in args.antigens.split(",")
                                if part.strip()),
        lapsed_min_days=args.lapsed_min_days, lapsed_max_days=args.lapsed_max_days,
        segment_size=args.segment_size, target_usable_units=args.target_usable,
        daily_booking_capacity=args.daily_capacity, duration_days=args.duration_days,
        budget_minor=args.budget_minor,
        min_response_rate=cli.exact_fraction(args.min_response_rate, "min_response_rate"),
        max_cost_per_usable_minor=args.max_cost_per_usable_minor,
        mix=ChannelMix(**{f"{channel}_{kind}": getattr(args, f"{channel}_{kind}")
                          for channel in CHANNELS
                          for kind in ("contacts", "cost_minor")}),
        recorded_at=at, actor=args.actor, notes=args.notes)
    item = RecallCampaignStore(store).launch(campaign, at=at, actor=args.actor)
    return _emit_item(args, item, out, 0 if item.assessment.pace_feasible else 1)


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    outcome = CampaignOutcome(
        outcome_id=args.id, campaign_id=args.campaign_id, day_index=args.day,
        contacted=args.contacted, responses=args.responses, bookings=args.bookings,
        donations=args.donations, usable_units=args.usable,
        spend_minor=args.spend_minor, recorded_at=at, actor=args.actor,
        notes=args.notes)
    item = RecallCampaignStore(store).record_outcome(outcome, at=at, actor=args.actor)
    return _emit_item(args, item, out, 1 if item.assessment.below_target else 0)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    campaigns = RecallCampaignStore(store)
    if args.campaign_id:
        item = campaigns.assess_campaign(args.campaign_id)
        lines = [_campaign_text(item)] + [
            f"  day {outcome.day_index}\tcontacted {outcome.contacted}"
            f"\tresponses {outcome.responses}\tbookings {outcome.bookings}"
            f"\tdonations {outcome.donations}\tusable {outcome.usable_units}"
            f"\tspend {outcome.spend_minor} minor" for outcome in item.outcomes]
        cli.emit(args, _campaign_payload(item), "\n".join(lines), out)
        return 1 if item.assessment.below_target else 0
    group = BloodGroup.parse(args.group) if args.group else None
    summary = campaigns.summary(blood_group=group, **cli.page_kwargs(args))
    payload: dict[str, object] = {
        "campaigns": [_campaign_payload(item) for item in summary.campaigns],
        "count": len(summary.campaigns), "total_segment": summary.total_segment,
        "total_contacted": summary.total_contacted,
        "total_usable": summary.total_usable, "total_target": summary.total_target,
        "total_spend_minor": summary.total_spend_minor,
        "below_target_campaigns": summary.below_target_campaigns,
        "stopped_campaigns": summary.stopped_campaigns,
        "overall_rate": _fraction(summary.overall_rate),
        "cost_per_usable_minor": _fraction(summary.cost_per_usable_minor),
        "worst_progress_campaign": summary.worst_progress_campaign,
    }
    header = (f"campaigns {len(summary.campaigns)}\tusable {summary.total_usable}"
              f"/{summary.total_target}\tbelow target"
              f" {summary.below_target_campaigns}\tstopped {summary.stopped_campaigns}")
    lines = [header, *[_campaign_text(item) for item in summary.campaigns]]
    cli.emit(args, payload,
             "\n".join(lines) if summary.campaigns else "no recall campaigns", out)
    return 1 if summary.below_target else 0


AREA = cli.DbArea("recall-campaign", register, cli.area_run(
    {"launch": _launch, "record": _record, "summary": _summary},
    "recall-campaign_command"))
