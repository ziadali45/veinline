"""Counselling commands: notify, attempt, session, partner, overdue.

Exit 1 carries the payload whenever the duty is still incomplete or
overdue, so scripts can branch on the code and still read why;
unusable input exits 2 as everywhere else.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import counselling as co
from veinline.cli import common as cli
from veinline.counselling_store import CounsellingStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date_or_none, utc_now


def _assessment_payload(item: co.NotificationAssessment) -> dict[str, object]:
    return {
        "notification": render_values(item.notification), "state": item.state.value,
        "complete": item.complete, "notified_at": cli.iso_or_none(item.notified_at),
        "attempts_made": item.attempts_made, "escalation": render_values(item.escalation),
        "counselling_required": item.counselling_required,
        "counselling_complete": item.counselling_complete,
        "partner_total": item.partner_total, "partner_resolved": item.partner_resolved,
        "partner_pending": item.partner_pending, "partner_overdue": item.partner_overdue,
        "is_overdue": item.is_overdue, "days_overdue": item.days_overdue,
    }


def _assessment_line(item: co.NotificationAssessment) -> str:
    note = item.notification
    line = (f"{note.notification_id}\t{note.donor_id}\t{note.trigger.value}\t{note.trigger_ref}"
            f"\t{item.state.value}\tdue {note.due_on.isoformat()}"
            f"\tattempts {item.attempts_made}/{co.MAX_ATTEMPTS}"
            f"\tnext {item.escalation.next_action}")
    if item.is_overdue:
        line += f"\toverdue {item.days_overdue}d"
    if item.partner_pending:
        line += f"\tpartners pending {item.partner_pending}"
    return line


def _rates_payload(rates: co.CompletionRates) -> dict[str, object]:
    return {
        "total": rates.total, "notified": rates.notified, "completed": rates.completed,
        "declined": rates.declined, "unreachable": rates.unreachable,
        "overdue": rates.overdue,
        "notification_rate": cli.fraction_payload(rates.notification_rate, decimal=True),
        "completion_rate": cli.fraction_payload(rates.completion_rate, decimal=True),
        "counselling_rate": cli.fraction_payload(rates.counselling_rate, decimal=True),
        "partner_rate": cli.fraction_payload(rates.partner_rate, decimal=True),
    }


def _emit_assessment(args: argparse.Namespace, item: co.NotificationAssessment,
                     out: TextIO, **extra: object) -> int:
    payload: dict[str, object] = {"assessment": _assessment_payload(item), **extra}
    cli.emit(args, payload, _assessment_line(item), out)
    return 0 if item.complete else 1


def register(sub: cli.SubParsers) -> None:
    counselling = sub.add_parser("counselling", help="donor notification and counselling")
    commands = counselling.add_subparsers(dest="counselling_command", required=True)
    notify = commands.add_parser("notify", help="open a donor notification duty")
    notify.add_argument("--id", required=True, help="unique notification identifier")
    notify.add_argument("--donor", required=True, help="registered donor identifier")
    notify.add_argument("--trigger", required=True,
                        help="confirmed_positive, incidental_finding, ferritin_deficient,"
                             " or deferral")
    notify.add_argument("--ref", required=True,
                        help="what triggered it: test code, result, or deferral identifier")
    notify.add_argument("--triggered-on", default=None, help="trigger date, YYYY-MM-DD")
    cli.add_notes_argument(notify)
    attempt = commands.add_parser("attempt", help="record one attempt to reach the donor")
    attempt.add_argument("--id", required=True, help="unique attempt identifier")
    attempt.add_argument("--notification", required=True, help="notification identifier")
    attempt.add_argument("--channel", required=True,
                         help="letter, registered_letter, phone, sms, email, or in_person")
    attempt.add_argument("--outcome", required=True,
                         help="contacted, declined, no_answer, message_left,"
                              " delivered_unconfirmed, or invalid_contact")
    cli.add_mutation_arguments(attempt)
    _register_more(commands)


def _notify(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    triggered_on = parse_date_or_none(args.triggered_on, "triggered-on") or utc_now().date()
    note = co.make_notification(args.id, args.donor,
                                co.NotificationTrigger.parse(args.trigger), args.ref,
                                triggered_on, created_by=args.actor, notes=args.notes)
    counselling = CounsellingStore(store)
    stored = counselling.open_notification(note, actor=args.actor)
    return _emit_assessment(args, counselling.assessment(stored.notification_id), out)


def _attempt(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    attempt = co.NotificationAttempt(
        args.id, args.notification, cli.at_moment(args),
        co.ContactChannel.parse(args.channel), co.AttemptOutcome.parse(args.outcome),
        args.actor, notes=args.notes)
    counselling = CounsellingStore(store)
    stored = counselling.record_attempt(attempt, actor=args.actor)
    return _emit_assessment(args, counselling.assessment(stored.notification_id), out,
                            attempt=render_values(stored))


def _register_more(commands: cli.SubParsers) -> None:
    session = commands.add_parser("session", help="record a counselling session")
    session.add_argument("--id", required=True, help="unique session identifier")
    session.add_argument("--notification", required=True, help="notification identifier")
    session.add_argument("--topics", required=True,
                         help="comma-separated checklist topics actually covered")
    session.add_argument("--referral-to", default="",
                         help="where the donor was referred; omit if no referral was made")
    session.add_argument("--understanding-confirmed", action="store_true",
                         help="the donor confirmed they understood")
    cli.add_mutation_arguments(session)
    partner = commands.add_parser("partner", help="open a partner-notification task")
    partner.add_argument("--id", required=True, help="unique task identifier")
    partner.add_argument("--notification", required=True, help="notification identifier")
    partner.add_argument("--partner-ref", required=True, help="opaque partner reference")
    partner.add_argument("--created-on", default=None, help="creation date, YYYY-MM-DD")
    cli.add_notes_argument(partner)
    resolve = commands.add_parser("partner-resolve", help="resolve a partner task")
    resolve.add_argument("task_id")
    resolve.add_argument("--outcome", required=True,
                         help="notified, declined, or unreachable")
    resolve.add_argument("--resolved-on", default=None, help="resolution date, YYYY-MM-DD")
    summary = commands.add_parser("summary", help="one donor's notification summary")
    summary.add_argument("donor_id")
    summary.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    overdue = commands.add_parser("overdue", help="overdue notifications and rates")
    overdue.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    cli.add_page_arguments(overdue)


def _session(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    topics = tuple(topic for topic in args.topics.split(",") if topic.strip())
    session = co.CounsellingSession(
        args.id, args.notification, cli.at_moment(args), args.actor, topics,
        bool(args.referral_to.strip()), args.referral_to, args.understanding_confirmed,
        notes=args.notes)
    counselling = CounsellingStore(store)
    stored = counselling.record_session(session, actor=args.actor)
    item = counselling.assessment(stored.notification_id)
    missing = co.missing_topics(stored, item.notification.trigger)
    return _emit_assessment(args, item, out, session=render_values(stored),
                            session_complete=co.session_completes(
                                stored, item.notification.trigger),
                            missing_topics=list(missing))


def _partner(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    created_on = parse_date_or_none(args.created_on, "created-on") or utc_now().date()
    task = co.make_partner_task(args.id, args.notification, args.partner_ref, created_on,
                                notes=args.notes)
    counselling = CounsellingStore(store)
    stored = counselling.create_partner_task(task, actor=args.actor)
    return _emit_assessment(args, counselling.assessment(stored.notification_id), out,
                            partner_task=render_values(stored))


def _partner_resolve(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    counselling = CounsellingStore(store)
    stored = counselling.resolve_partner_task(
        args.task_id, outcome=co.PartnerTaskStatus.parse(args.outcome), actor=args.actor,
        resolved_on=parse_date_or_none(args.resolved_on, "resolved-on"))
    return _emit_assessment(args, counselling.assessment(stored.notification_id), out,
                            partner_task=render_values(stored))


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = CounsellingStore(store).donor_summary(args.donor_id, as_of=cli.on_date(args))
    payload: dict[str, object] = {
        "donor_id": summary.donor_id, "as_of": summary.as_of.isoformat(),
        "assessments": [_assessment_payload(item) for item in summary.assessments],
        "rates": _rates_payload(summary.rates), "overdue_count": summary.overdue_count,
        "incomplete_count": len(summary.incomplete)}
    lines = [_assessment_line(item) for item in summary.assessments]
    cli.emit(args, payload, "\n".join(lines) or f"no notifications for {summary.donor_id}", out)
    return 1 if summary.incomplete or summary.overdue_count else 0


def _overdue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    counselling = CounsellingStore(store)
    day = cli.on_date(args)
    flagged = counselling.overdue(as_of=day, **cli.page_kwargs(args))
    service = counselling.completion_summary(as_of=day)
    payload: dict[str, object] = {
        "as_of": day.isoformat(), "count": len(flagged),
        "overdue": [_assessment_payload(item) for item in flagged],
        "rates": _rates_payload(service.rates),
        "by_trigger": {trigger.value: _rates_payload(rates)
                       for trigger, rates in service.by_trigger.items()}}
    lines = [_assessment_line(item) for item in flagged]
    cli.emit(args, payload, "\n".join(lines) or "no overdue notifications", out)
    return 1 if flagged else 0

AREA = cli.DbArea("counselling", register, cli.area_run(
    {"notify": _notify, "attempt": _attempt, "session": _session, "partner": _partner,
     "partner-resolve": _partner_resolve, "summary": _summary, "overdue": _overdue},
    "counselling_command"))
