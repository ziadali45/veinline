"""Hospital transfusion committee commands.

``meet`` and ``action`` are containers: their ``add``/``close``
verbs mutate and are role-checked, their ``list`` verbs only read.
``summary`` and ``action list`` print the full overdue payload and
exit 1 while anything needs attention, so scripts can alert on
the code while the evidence stays in the output. Unusable input
is exit 2; state conflicts are exit 1 via the typed error codes.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import committee
from veinline.cli import common as cli
from veinline.committee_store import CommitteeStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_date_or_none


def _kpi_entry(kpi: committee.KpiPack | None) -> dict[str, object] | None:
    if kpi is None:
        return None
    return {**render_values(kpi, storage=False),
            "wastage_rate": str(kpi.wastage_rate) if kpi.wastage_rate is not None else None,
            "ct_ratio": str(kpi.ct_ratio) if kpi.ct_ratio is not None else None,
            "single_unit_rate": (str(kpi.single_unit_rate)
                                 if kpi.single_unit_rate is not None else None),
            "wastage_rate_payload": cli.decimal_fraction_payload(kpi.wastage_rate),
            "ct_ratio_payload": cli.decimal_fraction_payload(kpi.ct_ratio),
            "single_unit_rate_payload": cli.decimal_fraction_payload(
                kpi.single_unit_rate),
            "breach_codes": list(kpi.breach_codes)}


def _meeting_entry(meeting: committee.CommitteeMeeting) -> dict[str, object]:
    return render_values(
        meeting, storage=False, quorate=meeting.quorate,
        next_due_on=meeting.next_due_on.isoformat(),
        agenda_missing=list(meeting.agenda_missing),
        agenda_completeness=str(meeting.agenda_completeness),
        agenda_completeness_payload=cli.decimal_fraction_payload(
            meeting.agenda_completeness),
        kpi=_kpi_entry(meeting.kpi))


def _meeting_line(meeting: committee.CommitteeMeeting) -> str:
    kpi = meeting.kpi
    return (f"{meeting.meeting_id}\t{meeting.hospital_id}\t{meeting.held_on.isoformat()}"
            f"\tcadence {meeting.cadence_months}m\tnext {meeting.next_due_on.isoformat()}"
            f"\t{'quorate' if meeting.quorate else 'not quorate'}"
            f"\tagenda {meeting.agenda_completeness}\twastage {kpi.wastage_rate}"
            f"\tct {kpi.ct_ratio}\tsingle-unit {kpi.single_unit_rate}")


def _meet_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    meeting = CommitteeStore(store).record_meeting(committee.CommitteeMeeting(
        meeting_id=args.id, hospital_id=args.hospital,
        held_on=parse_date(args.held_on, "held-on"), cadence_months=args.cadence_months,
        chair=args.chair, attendees=args.attendees, quorum=args.quorum,
        agenda_items=tuple(args.agenda or ()),
        period_start=parse_date(args.period_start, "period-start"),
        period_end=parse_date(args.period_end, "period-end"),
        issued_units=args.issued_units, wasted_units=args.wasted_units,
        crossmatched_units=args.crossmatched_units,
        transfused_units=args.transfused_units,
        transfusion_episodes=args.transfusion_episodes,
        single_unit_episodes=args.single_unit_episodes, notes=args.notes),
        actor=args.actor)
    return cli.emit(args, {"meeting": _meeting_entry(meeting)},
                    _meeting_line(meeting), out)


def _meet_list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    meetings = CommitteeStore(store).list_meetings(
        hospital_id=args.hospital, **cli.page_kwargs(args))
    return cli.emit_listing(args, "meetings", [_meeting_entry(m) for m in meetings],
                            [_meeting_line(m) for m in meetings],
                            "no committee meetings", out=out)


def _action_entry(aged: committee.ActionAgeing) -> dict[str, object]:
    return render_values(aged.action, storage=False, age_days=aged.age_days,
                         overdue_days=aged.overdue_days,
                         escalation=aged.escalation.value, bucket=aged.bucket)


def _action_line(aged: committee.ActionAgeing) -> str:
    action = aged.action
    return (f"{action.action_id}\t{action.hospital_id}\t{action.status.value}"
            f"\t{action.priority.value}\towner {action.owner}"
            f"\tdue {action.due_on.isoformat()}\tage {aged.age_days}d"
            f"\toverdue {aged.overdue_days}d\t{aged.escalation.value}\t{action.title}")


def _emit_action(args: argparse.Namespace, aged: committee.ActionAgeing,
                 out: TextIO) -> int:
    return cli.emit(args, {"action": _action_entry(aged)}, _action_line(aged), out)


def _action_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    committee_store = CommitteeStore(store)
    meeting = committee_store.get_meeting(args.meeting)
    opened = parse_date_or_none(args.opened_on, "opened-on") or meeting.held_on
    action = committee_store.add_action(committee.CommitteeAction(
        action_id=args.id, meeting_id=args.meeting, hospital_id=meeting.hospital_id,
        title=args.title, owner=args.owner,
        priority=committee.ActionPriority.parse(args.priority),
        opened_on=opened, due_on=parse_date(args.due_on, "due-on"),
        notes=args.notes), actor=args.actor)
    return _emit_action(args, committee.age_action(action, opened), out)


def _action_close(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    closed_on = parse_date(args.closed_on, "closed-on")
    action = CommitteeStore(store).close_action(
        args.id, closed_on, args.closure_note, actor=args.actor)
    return _emit_action(args, committee.age_action(action, closed_on), out)


def _action_list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on, actions = cli.on_date(args), CommitteeStore(store).list_actions(
        hospital_id=args.hospital, meeting_id=args.meeting, **cli.page_kwargs(args))
    aged = [committee.age_action(a, on) for a in actions if a.opened_on <= on]
    overdue = [item for item in aged if item.overdue_days > 0
               and not item.action.closed_as_of(on)]
    payload: dict[str, object] = {"on": on.isoformat(),
        "actions": [_action_entry(i) for i in aged], "count": len(aged),
        "overdue_count": len(overdue), "needs_attention": bool(overdue)}
    cli.emit(args, payload,
             "\n".join(_action_line(item) for item in aged) or "no committee actions",
             out)
    return 1 if overdue else 0


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = cli.on_date(args)
    summary = CommitteeStore(store).summary(args.hospital, on)
    cadence = summary.cadence
    payload: dict[str, object] = {"hospital_id": summary.hospital_id,
        "on": on.isoformat(),
        "cadence": {**render_values(cadence, storage=False),
                    "compliance_payload": cli.decimal_fraction_payload(
                        cadence.compliance)},
        "latest_meeting_id": summary.latest_meeting_id,
        "latest_quorate": summary.latest_quorate, "kpi": _kpi_entry(summary.kpi),
        "agenda_completeness": (str(summary.agenda_completeness)
                                if summary.agenda_completeness is not None else None),
        "agenda_missing": list(summary.agenda_missing),
        "actions_total": summary.actions_total, "actions_open": summary.actions_open,
        "actions_closed": summary.actions_closed,
        "closure_rate": (str(summary.closure_rate)
                         if summary.closure_rate is not None else None),
        "closure_rate_payload": cli.decimal_fraction_payload(summary.closure_rate),
        "on_time_closure_rate_payload": cli.decimal_fraction_payload(
            summary.on_time_closure_rate),
        "overdue": [_action_entry(item) for item in summary.overdue],
        "overdue_count": len(summary.overdue),
        "ageing_buckets": dict(summary.ageing_buckets),
        "escalations": dict(summary.escalations),
        "reason_codes": list(summary.reason_codes), "needs_attention": summary.needs_attention}
    lines = [f"{summary.hospital_id}\ton {on.isoformat()}"
             f"\tmeetings {cadence.meetings_held}/{cadence.expected_meetings}"
             f"\tnext due {cadence.next_due_on}\tclosure {summary.closure_rate}"
             f"\topen {summary.actions_open}\toverdue {len(summary.overdue)}"]
    lines.extend(_action_line(item) for item in summary.overdue)
    if summary.reason_codes:
        lines.append("needs attention: " + ", ".join(summary.reason_codes))
    return cli.emit_verdict(args, payload, "\n".join(lines), out, ok=not (summary.needs_attention))


def _add_verb(verbs: cli.SubParsers, help_text: str) -> argparse.ArgumentParser:
    add = verbs.add_parser("add", help=help_text)
    add.add_argument("--id", required=True)
    cli.add_notes_argument(add)
    return add


def _listing(verbs: cli.SubParsers, help_text: str) -> argparse.ArgumentParser:
    listing = verbs.add_parser("list", help=help_text)
    listing.add_argument("--hospital", default=None)
    cli.add_page_arguments(listing)
    return listing


def _register_meet(commands: cli.SubParsers) -> None:
    meet = commands.add_parser("meet", help="committee meetings")
    verbs = meet.add_subparsers(dest="meet_command", required=True)
    add = _add_verb(verbs, "record a committee meeting and KPI pack")
    add.add_argument("--hospital", required=True)
    add.add_argument("--held-on", required=True, help="YYYY-MM-DD")
    add.add_argument("--cadence-months", type=int, default=3, help="1, 2, 3 or 6")
    add.add_argument("--chair", required=True)
    add.add_argument("--attendees", type=int, required=True)
    add.add_argument("--quorum", type=int, required=True)
    add.add_argument("--agenda", action="append", default=None,
                     help="agenda item identifier; repeatable")
    add.add_argument("--period-start", required=True, help="YYYY-MM-DD")
    add.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    for flag in ("--issued-units", "--wasted-units", "--crossmatched-units",
                 "--transfused-units", "--transfusion-episodes",
                 "--single-unit-episodes"):
        add.add_argument(flag, type=int, default=0)
    _listing(verbs, "list committee meetings")


def _register_action(commands: cli.SubParsers) -> None:
    action = commands.add_parser("action", help="committee actions")
    verbs = action.add_subparsers(dest="action_command", required=True)
    add = _add_verb(verbs, "raise an action from a quorate meeting")
    add.add_argument("--meeting", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--owner", required=True)
    add.add_argument("--priority", default="routine",
                     help="routine, high or critical")
    add.add_argument("--opened-on", default=None, help="YYYY-MM-DD; default meeting date")
    add.add_argument("--due-on", required=True, help="YYYY-MM-DD")
    close = verbs.add_parser("close", help="close an open committee action")
    close.add_argument("id")
    close.add_argument("--closed-on", required=True, help="YYYY-MM-DD")
    close.add_argument("--closure-note", required=True)
    listing = _listing(verbs, "list actions aged as of a date")
    listing.add_argument("--meeting", default=None)
    listing.add_argument("--on", default=None, help="YYYY-MM-DD")


def register_committee(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("committee", help="hospital transfusion committee")
    commands = parser.add_subparsers(dest="committee_command", required=True)
    _register_meet(commands)
    _register_action(commands)
    summary = commands.add_parser("summary", help="committee governance summary")
    summary.add_argument("--hospital", required=True)
    summary.add_argument("--on", default=None, help="YYYY-MM-DD")


_MEET = {"add": _meet_add, "list": _meet_list}
_ACTION = {"add": _action_add, "close": _action_close, "list": _action_list}


def _run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    if args.committee_command == "meet":
        return _MEET[args.meet_command](args, store, out)
    if args.committee_command == "action":
        return _ACTION[args.action_command](args, store, out)
    return _summary(args, store, out)


AREA = cli.DbArea("committee", register_committee, _run)
