"""Post-donation commands: report, triage, action, notify, standing.

``report`` records a donor-initiated report and exits 1 while
components from the donation need action; ``action`` quarantines
in-stock units and records hospital notices and lookback referrals,
exiting 1 while either external follow-up is owed. ``standing``
exits 1 while a case is open or an SLA deadline was breached, and
``summary`` exits 1 while any open case breaches. The donor letter
never carries hospital, component, or patient data. Bad input
exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import post_donation as pd
from veinline.cli import common as cli
from veinline.post_donation_store import PostDonationStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date

_CATEGORIES = ", ".join(item.value for item in pd.PdiCategory)
_CHANNELS = ", ".join(item.value for item in pd.ReporterChannel)
_NOTIFY_CHANNELS = ", ".join(item.value for item in pd.NotificationChannel)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "post-donation", "post-donation information and donor letters")
    report = commands.add_parser(
        "report", help="record a donor report; exit 1 while action is needed")
    report.add_argument("report_id")
    report.add_argument("--donor", required=True, help="registered donor identifier")
    report.add_argument("--donation", required=True, help="donation identifier")
    report.add_argument("--donated-on", required=True, help="donation date, YYYY-MM-DD")
    report.add_argument("--onset", required=True, help="onset date, YYYY-MM-DD")
    report.add_argument("--category", required=True, help=_CATEGORIES)
    report.add_argument("--details", required=True, help="what the donor reported")
    report.add_argument("--channel", required=True, help=_CHANNELS)
    cli.add_mutation_arguments(report)
    for verb, help_text in (
            ("triage", "mark a received case triaged"),
            ("action", "quarantine stock, record notices; exit 1 on follow-up"),
            ("close", "close an actioned case")):
        stage = commands.add_parser(verb, help=help_text)
        stage.add_argument("report_id")
        cli.add_mutation_arguments(stage)
    notify = commands.add_parser("notify", help="record donor letter dispatch")
    notify.add_argument("notification_id")
    notify.add_argument("--report", required=True, help="report identifier")
    notify.add_argument("--channel", required=True, help=_NOTIFY_CHANNELS)
    notify.add_argument("--dispatched-on", required=True,
                        help="dispatch date, YYYY-MM-DD")
    cli.add_mutation_arguments(notify)
    letter = commands.add_parser("letter", help="render the donor letter")
    letter.add_argument("report_id")
    standing = commands.add_parser(
        "standing", help="judge a case; exit 1 while open or breached")
    standing.add_argument("report_id")
    cli.add_at_argument(standing)
    listing = commands.add_parser("list", help="list post-donation reports")
    listing.add_argument("--status", default=None,
                         help="received, triaged, actioned, or closed")
    listing.add_argument("--donor", default=None, help="donor identifier")
    listing.add_argument("--category", default=None, help=_CATEGORIES)
    cli.add_page_arguments(listing)
    summary = commands.add_parser(
        "summary", help="queue counts; exit 1 while a case breaches SLA")
    cli.add_at_argument(summary)
    overdue = commands.add_parser("overdue", help="open cases breaching SLA")
    cli.add_at_argument(overdue)


def _assessment_payload(judged: pd.PdiAssessment) -> dict[str, object]:
    return {
        "triggered": judged.triggered, "window_days": judged.window_days,
        "onset_days_after_donation": judged.onset_days_after_donation,
        "needs_action": judged.needs_action,
        "reason_codes": list(judged.reason_codes),
        "deferral": {"kind": judged.deferral.kind.value,
                     "days": judged.deferral.days,
                     "until": cli.iso_or_none(judged.deferral.until),
                     "reason": judged.deferral.reason},
        "dispositions": [render_values(item) for item in judged.dispositions],
    }


def _report_line(report: pd.PdiReport) -> str:
    return (f"{report.report_id}\tdonor {report.donor_id}"
            f"\tdonation {report.donation_id}\t{report.category.value}"
            f"\tonset {report.onset_on.isoformat()}\t{report.status.value}")


def _report(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    report = pd.PdiReport(
        report_id=args.report_id, donor_id=args.donor,
        donation_id=args.donation,
        donated_on=parse_date(args.donated_on, "donated_on"), reported_at=at,
        onset_on=parse_date(args.onset, "onset"),
        category=pd.PdiCategory.parse(args.category), details=args.details,
        channel=pd.ReporterChannel.parse(args.channel),
        actor=args.actor, notes=args.notes)
    area = PostDonationStore(store)
    stored = area.report(report, at=at, actor=args.actor)
    judged = area.assess(stored.report_id)
    text = (f"{_report_line(stored)}\ttriggered {judged.triggered}"
            f"\tdeferral {judged.deferral.kind.value}")
    cli.emit(args, {"report": render_values(stored),
                    "assessment": _assessment_payload(judged)}, text, out)
    return 1 if judged.needs_action else 0


def _stage(args: argparse.Namespace, store: Store, out: TextIO,
           verb: str) -> int:
    area = PostDonationStore(store)
    at = cli.at_moment(args)
    if verb == "action":
        judged = area.action(args.report_id, at=at, actor=args.actor)
        report = area.get(args.report_id)
        follow_up = (judged.count(pd.Disposition.HOSPITAL_RECALL_NOTICE)
                     + judged.count(pd.Disposition.RECIPIENT_LOOKBACK_REFERRAL))
        text = (f"{_report_line(report)}"
                f"\tquarantine {judged.count(pd.Disposition.QUARANTINE)}"
                f"\thospital notices "
                f"{judged.count(pd.Disposition.HOSPITAL_RECALL_NOTICE)}"
                f"\tlookback referrals "
                f"{judged.count(pd.Disposition.RECIPIENT_LOOKBACK_REFERRAL)}")
        cli.emit(args, {"report": render_values(report),
                        "assessment": _assessment_payload(judged),
                        "actions": [render_values(item)
                                    for item in area.actions(args.report_id)]},
                 text, out)
        return 1 if follow_up else 0
    advance = area.triage if verb == "triage" else area.close
    report = advance(args.report_id, at=at, actor=args.actor)
    return cli.emit(args, {"report": render_values(report)},
                    _report_line(report), out)


def _notify(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = PostDonationStore(store)
    report = area.get(args.report)
    judged = area.assess(args.report)
    notification = pd.DonorNotification(
        notification_id=args.notification_id, report_id=report.report_id,
        donor_id=report.donor_id, template=pd.select_template(report, judged),
        channel=pd.NotificationChannel.parse(args.channel),
        dispatched_on=parse_date(args.dispatched_on, "dispatched_on"),
        actor=args.actor, notes=args.notes)
    sent = area.notify(notification, at=cli.at_moment(args), actor=args.actor)
    text = (f"{sent.notification_id}\treport {sent.report_id}"
            f"\tdonor {sent.donor_id}\t{sent.template.value}"
            f"\tvia {sent.channel.value} on {sent.dispatched_on.isoformat()}")
    return cli.emit(args, {"notification": render_values(sent)}, text, out)


def _letter(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = PostDonationStore(store)
    report = area.get(args.report_id)
    judged = area.assess(args.report_id)
    letter = pd.render_letter(report, judged)
    payload: dict[str, object] = {
        "report_id": report.report_id,
        "template": pd.select_template(report, judged).value,
        "letter": letter}
    return cli.emit(args, payload, letter.rstrip("\n"), out)


def _standing(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    standing = PostDonationStore(store).standing(
        args.report_id, as_of=cli.at_moment(args))
    payload: dict[str, object] = {
        "report": render_values(standing.report),
        "assessment": _assessment_payload(standing.assessment),
        "sla": {"triage_deadline": standing.sla.triage_deadline.isoformat(),
                "hospital_notice_deadline": cli.iso_or_none(
                    standing.sla.hospital_notice_deadline),
                "triage_breached": standing.sla.triage_breached,
                "hospital_notice_breached": standing.sla.hospital_notice_breached,
                "breached": standing.sla.breached,
                "reason_codes": list(standing.sla.reason_codes)},
        "actions": [render_values(item) for item in standing.actions],
        "notifications": [render_values(item)
                          for item in standing.notifications],
    }
    text = (f"{_report_line(standing.report)}"
            f"\ttriggered {standing.assessment.triggered}"
            f"\ttriage by {standing.sla.triage_deadline.isoformat()}"
            f"\tbreached {standing.sla.breached}")
    ok = (standing.report.status is pd.CaseStatus.CLOSED
          and not standing.sla.breached)
    return cli.emit_verdict(args, payload, text, out, ok=ok)


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    reports = PostDonationStore(store).list_reports(
        status=cli.parse_or_none(pd.CaseStatus, args.status),
        donor_id=args.donor,
        category=cli.parse_or_none(pd.PdiCategory, args.category),
        **cli.page_kwargs(args))
    return cli.emit_listing(
        args, "reports", [render_values(item) for item in reports],
        [_report_line(item) for item in reports], "no reports", out=out)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = PostDonationStore(store).summary(as_of=cli.at_moment(args))
    text = (f"total {summary.total}\treceived {summary.received}"
            f"\ttriaged {summary.triaged}\tactioned {summary.actioned}"
            f"\tclosed {summary.closed}\tsla breached {summary.sla_breached}")
    return cli.emit_verdict(args, {"summary": render_values(summary)}, text,
                            out, ok=summary.sla_breached == 0)


def _overdue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    reports = PostDonationStore(store).overdue(as_of=cli.at_moment(args))
    cli.emit_listing(args, "reports", [render_values(item) for item in reports],
                     [_report_line(item) for item in reports],
                     "no overdue reports", out=out)
    return 1 if reports else 0


AREA = cli.DbArea("post-donation", register, cli.area_run(
    {"report": _report,
     "triage": lambda args, store, out: _stage(args, store, out, "triage"),
     "action": lambda args, store, out: _stage(args, store, out, "action"),
     "close": lambda args, store, out: _stage(args, store, out, "close"),
     "notify": _notify, "letter": _letter, "standing": _standing,
     "list": _list, "summary": _summary, "overdue": _overdue},
    "post-donation_command"))
