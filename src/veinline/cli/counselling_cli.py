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


AREA = cli.DbArea("counselling", register, cli.area_run(
    {"notify": _notify, "attempt": _attempt}, "counselling_command"))
