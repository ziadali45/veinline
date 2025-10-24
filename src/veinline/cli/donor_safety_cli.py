"""Donor-safety commands: report, followup, events, summary.

Exit 1 carries the payload when a reported event is severe
(grade 3+), a follow-up finds the donor worsened/referred or still
overdue, an events list contains a severe event, or a summary
period holds severe events or an overdue chase; unusable input
exits 2. Rates travel as exact fractions beside a rounded decimal.
"""

from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta, timezone
from typing import TextIO

from veinline import donor_safety as ds
from veinline.cli import common as cli
from veinline.donor_safety_store import DonorSafetyStore, DonorSafetySummary
from veinline.failures import reject
from veinline.reactions import AlternativeCause
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_datetime, utc_now


def _event_payload(event: ds.DonorSafetyEvent) -> dict[str, object]:
    assessed = ds.assess_event(event.event_type, onset_minutes=event.onset_minutes,
                               evidence=event.evidence,
                               alternative=event.alternative_cause)
    definition = ds.definition_for(event.event_type)
    payload = render_values(event)
    payload.update({
        "category": definition.category, "severe": event.is_severe,
        "severity_reasons": list(assessed.severity_reasons),
        "imputability_reasons": list(assessed.imputability_reasons),
        "timing_compatible": assessed.timing_compatible,
        "alert_per_10000": cli.fraction_payload(definition.alert_per_10000,
                                                decimal=True),
    })
    return payload


def _state_payload(state: ds.FollowUpState) -> dict[str, object]:
    return {"event_id": state.event_id, "attempts": state.attempts,
            "completed": state.completed,
            "completed_at": cli.iso_or_none(state.completed_at),
            "due_at": state.due_at.isoformat(), "overdue": state.overdue,
            "last_outcome": state.last_outcome.value if state.last_outcome else None}


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "donor-safety",
                                 "donor adverse-event surveillance")
    report = commands.add_parser("report", help="report a donor adverse event")
    report.add_argument("--id", required=True, help="event identifier")
    report.add_argument("--donor", required=True, help="registered donor identifier")
    report.add_argument("--donation", default=None,
                        help="linked donation; site/experience derive from it")
    report.add_argument("--type", required=True,
                        help="vasovagal, haematoma, nerve_injury, arterial_puncture,"
                             " citrate_toxicity, allergic, thrombophlebitis,"
                             " air_embolism, other")
    report.add_argument("--site", default="",
                        help="collection site (required without --donation)")
    report.add_argument("--experience", default=None,
                        help="first_time or repeat (required without --donation)")
    cli.add_datetime_argument(report, "--occurred-at", required=True)
    cli.add_datetime_argument(report, "--reported-at")
    report.add_argument("--onset-minutes", type=int, required=True,
                        help="minutes from needle insertion to onset")
    report.add_argument("--symptoms", required=True)
    report.add_argument("--treatment", default="")
    report.add_argument("--evidence", action="append", default=[],
                        help="evidence code; repeatable, see docs/donor-safety.md")
    report.add_argument("--risk-factor", action="append", default=[],
                        help="risk factor code; repeatable")
    report.add_argument("--alternative-cause", default="none",
                        help="none, possible, or definite")
    cli.add_notes_argument(report)
    followup = commands.add_parser("followup", help="record a follow-up attempt")
    followup.add_argument("--id", required=True, help="follow-up identifier")
    followup.add_argument("--event", required=True, help="event identifier")
    followup.add_argument("--method", required=True,
                          help="phone, text, email, letter, or in_person")
    followup.add_argument("--outcome", required=True,
                          help="resolved, improving, unchanged, worsened, referred,"
                               " unreachable, or declined")
    cli.add_datetime_argument(followup, "--at", required=True)
    cli.add_datetime_argument(followup, "--next-due-at")
    cli.add_notes_argument(followup)
    events = commands.add_parser("events", help="list donor safety events")
    events.add_argument("--donor", default=None)
    events.add_argument("--type", default=None)
    events.add_argument("--site", default=None)
    cli.add_page_arguments(events)
    summary = commands.add_parser("summary", help="period rates and chase return")
    summary.add_argument("--from", dest="from_date", required=True,
                         help="first date, YYYY-MM-DD (inclusive)")
    summary.add_argument("--to", dest="to_date", required=True,
                         help="last date, YYYY-MM-DD (inclusive)")
    cli.add_at_argument(summary)


def _report(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    event_type = ds.DonorEventType.parse(args.type)
    alternative = AlternativeCause.parse(args.alternative_cause)
    evidence = ds.normalise_evidence(tuple(args.evidence))
    assessed = ds.assess_event(event_type, onset_minutes=args.onset_minutes,
                               evidence=evidence, alternative=alternative)
    if args.donation and args.experience:
        reject("--experience derives from --donation; do not state both",
               "experience_derived_from_donation")
    if not args.donation and not args.experience:
        reject("--experience is required without --donation", "experience_required")
    occurred_at = parse_datetime(args.occurred_at, "occurred_at")
    reported_at = parse_datetime(args.reported_at, "reported_at") \
        if args.reported_at else utc_now()
    event = ds.DonorSafetyEvent(
        event_id=args.id, donor_id=args.donor, donation_id=args.donation,
        event_type=event_type, severity=assessed.severity,
        imputability=assessed.imputability, alternative_cause=alternative,
        site_name=args.site,
        experience=ds.DonorExperience.parse(args.experience)
        if args.experience else ds.DonorExperience.REPEAT,
        occurred_at=occurred_at, reported_at=reported_at,
        onset_minutes=args.onset_minutes, symptoms=args.symptoms,
        treatment=args.treatment, evidence=evidence,
        risk_factors=tuple(args.risk_factor),
        follow_up_due_at=ds.follow_up_due_at(event_type, assessed.severity,
                                             occurred_at),
        actor=args.actor, notes=args.notes)
    stored = DonorSafetyStore(store).record_event(event, actor=args.actor,
                                                  now=reported_at)
    text = (f"{stored.event_id}: {stored.event_type.value} {stored.severity.value}"
            f" {stored.imputability.value} at {stored.site_name}"
            f" ({stored.experience.value}); follow-up due"
            f" {stored.follow_up_due_at.isoformat()}")
    cli.emit(args, {"event": _event_payload(stored)}, text, out)
    return 1 if stored.is_severe else 0


def _followup(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = ds.FollowUpOutcome.parse(args.outcome)
    attempted_at = parse_datetime(args.at, "at")
    attempt = ds.DonorSafetyFollowUp(
        followup_id=args.id, event_id=args.event, attempted_at=attempted_at,
        method=ds.FollowUpMethod.parse(args.method), outcome=outcome,
        symptoms_resolved=outcome is ds.FollowUpOutcome.RESOLVED,
        next_due_at=parse_datetime(args.next_due_at, "next_due_at")
        if args.next_due_at else None,
        actor=args.actor, notes=args.notes)
    stored, state = DonorSafetyStore(store).record_follow_up(
        attempt, actor=args.actor, now=attempted_at)
    payload: dict[str, object] = {"followup": render_values(stored), "state": _state_payload(state)}
    text = (f"{stored.event_id}: follow-up {stored.outcome.value}"
            f" via {stored.method.value};"
            + (" completed" if state.completed
               else f" next chase {state.due_at.isoformat()}"
               + (" (overdue)" if state.overdue else "")))
    cli.emit(args, payload, text, out)
    return 1 if outcome.needs_attention or state.overdue else 0


def _events(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    event_type = ds.DonorEventType.parse(args.type) if args.type else None
    listed = DonorSafetyStore(store).list_events(
        donor_id=args.donor, event_type=event_type, site_name=args.site,
        **cli.page_kwargs(args))
    entries = [_event_payload(event) for event in listed]
    lines = [f"{e.event_id} {e.occurred_at.date().isoformat()} {e.event_type.value}"
             f" {e.severity.value} {e.imputability.value} {e.site_name}"
             f" {e.experience.value}" for e in listed]
    cli.emit_listing(args, "events", entries, lines, "no donor safety events",
                     out=out)
    return 1 if any(event.is_severe for event in listed) else 0



def _cell_payload(cell: ds.RateCell) -> dict[str, object]:
    return {"key": cell.key, "events": cell.events,
            "severe_events": cell.severe_events, "donations": cell.donations,
            "rate_per_10000": cli.fraction_payload(cell.rate, decimal=True)}


def _period_payload(period: ds.PeriodRate) -> dict[str, object]:
    return {"label": period.label, "events": period.events,
            "donations": period.donations,
            "rate_per_10000": cli.fraction_payload(period.rate, decimal=True)}


def _summary_payload(summary: DonorSafetySummary) -> dict[str, object]:
    completion = summary.completion
    trend = summary.trend
    comparison = summary.comparison
    return {
        "start": summary.start.isoformat(), "end": summary.end.isoformat(),
        "as_of": summary.as_of.isoformat(), "donations": summary.donations,
        "total_events": summary.total_events,
        "severe_events": summary.severe_events,
        "unlinked_events": summary.unlinked_events,
        "overall_rate_per_10000": cli.fraction_payload(summary.overall_rate,
                                                       decimal=True),
        "by_type": [_cell_payload(cell) for cell in summary.by_type],
        "by_site": [_cell_payload(cell) for cell in summary.by_site],
        "by_experience": [_cell_payload(cell) for cell in summary.by_experience],
        "risk_factors": [
            {"factor": cell.factor, "events": cell.events,
             "severe_events": cell.severe_events,
             "share_of_events": cli.fraction_payload(cell.share_of_events,
                                                     decimal=True),
             "share_of_severe": cli.fraction_payload(cell.share_of_severe,
                                                     decimal=True)}
            for cell in summary.risk_factors],
        "follow_up": {
            "due_events": completion.due_events,
            "completed": completion.completed,
            "completed_on_time": completion.completed_on_time,
            "overdue": completion.overdue,
            "completion": cli.fraction_payload(completion.completion, decimal=True),
            "on_time": cli.fraction_payload(completion.on_time, decimal=True),
            "mean_days_to_complete": cli.fraction_payload(
                completion.mean_days_to_complete, decimal=True)},
        "overdue_event_ids": list(summary.overdue_event_ids),
        "severe_event_ids": list(summary.severe_event_ids),
        "alert_types": list(summary.alert_types),
        "trend": {"verdict": trend.verdict,
                  "periods": [_period_payload(p) for p in trend.periods],
                  "slope_per_period": cli.fraction_payload(
                      trend.slope_per_period, decimal=True),
                  "mean_rate_per_10000": cli.fraction_payload(
                      trend.mean_rate, decimal=True),
                  "relative_slope": cli.fraction_payload(
                      trend.relative_slope, decimal=True)},
        "comparison": {"current": _period_payload(comparison.current),
                       "prior": _period_payload(comparison.prior),
                       "ratio": cli.fraction_payload(comparison.ratio,
                                                     decimal=True),
                       "difference_per_10000": cli.fraction_payload(
                           comparison.difference_per_10000, decimal=True),
                       "signal": comparison.signal},
        "needs_action": summary.needs_action,
    }


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    first = parse_date(args.from_date, "from")
    last = parse_date(args.to_date, "to")
    if last < first:
        reject("--to cannot be before --from", "summary_period_empty")
    start = datetime.combine(first, time.min, tzinfo=timezone.utc)
    end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=timezone.utc)
    summary = DonorSafetyStore(store).summary(start, end, now=cli.at_moment(args))
    rate = summary.overall_rate
    rate_text = f"{rate} per 10,000" if rate is not None else "no denominator"
    lines = [f"donor safety {first.isoformat()}..{last.isoformat()}:"
             f" {summary.total_events} events ({summary.severe_events} severe)"
             f" over {summary.donations} donations, {rate_text}"]
    lines += [f"  {cell.key}: {cell.events} events, {cell.rate} per 10,000"
              for cell in summary.by_type if cell.events]
    completion = summary.completion
    lines.append(f"  follow-up: {completion.completed}/{completion.due_events}"
                 f" completed, {completion.overdue} overdue;"
                 f" trend {summary.trend.verdict}")
    if summary.alert_types:
        lines.append(f"  alert types: {', '.join(summary.alert_types)}")
    cli.emit(args, {"summary": _summary_payload(summary)}, "\n".join(lines), out)
    return 1 if summary.needs_action else 0


AREA = cli.DbArea("donor-safety", register, cli.area_run(
    {"report": _report, "followup": _followup, "events": _events,
     "summary": _summary},
    "donor-safety_command"))
