"""Donor appointment commands: session, book, list, summary.

Exit 1 carries the payload when a booking is refused (session full
under the overbooking limit, a slot clash, or the donor ineligible
for the session date) or only waitlisted, and when a summary's
expected attendance exceeds real places; unusable input exits 2.
Places, weights, and expectations travel as exact fractions beside
a rounded decimal, never as floats.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import appointments as appt
from veinline.appointments_store import AppointmentStore, BookingResult
from veinline.cli import common as cli
from veinline.donations import DonationType
from veinline.records import render_values
from veinline.retention import DistanceBand
from veinline.store import Store
from veinline.timeutil import parse_date, parse_datetime


def _capacity_payload(breakdown: appt.CapacityBreakdown) -> dict[str, object]:
    return render_values(breakdown)


def _plan_payload(plan: appt.SessionPlan) -> dict[str, object]:
    payload = render_values(plan)
    payload.update({
        "window_minutes": plan.window_minutes,
        "effective_chairs": plan.effective_chairs,
        "capacity_places": appt.capacity_places(plan),
        "overbook_places": appt.overbook_places(plan),
        "booking_limit_places": appt.booking_limit_places(plan),
        "slot_count": len(appt.slot_starts(plan)),
        "slot_capacity": appt.slot_capacity(plan),
        "capacities": [_capacity_payload(appt.session_capacity(plan, kind))
                       for kind in DonationType],
    })
    return payload


def _appointment_payload(appointment: appt.Appointment) -> dict[str, object]:
    payload = render_values(appointment)
    payload.update({
        "ends_at": appointment.ends_at.isoformat(),
        "weight": cli.decimal_fraction_payload(appointment.weight),
        "no_show_band": appt.NoShowBand.for_score(appointment.no_show_score).value,
    })
    return payload


def _booking_payload(result: BookingResult) -> dict[str, object]:
    eligibility = result.eligibility
    return {
        "outcome": result.decision.outcome.value,
        "reason_codes": list(result.decision.reason_codes),
        "remaining_places_before": cli.decimal_fraction_payload(
            result.decision.remaining_before),
        "waitlist_position": result.waitlist_position,
        "eligibility": {
            "eligible": eligibility.eligible,
            "reason_codes": list(eligibility.reason_codes),
            "reassess_on": cli.iso_or_none(eligibility.reassess_on),
            "earliest_on": cli.iso_or_none(eligibility.earliest_on),
        },
        "appointment": (_appointment_payload(result.appointment)
                        if result.appointment is not None else None),
        "reminders": [render_values(reminder) for reminder in result.reminders],
    }


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "appointments",
                                 "donor appointments and session planning")
    session = commands.add_parser("session", help="plan an appointment session")
    session.add_argument("--id", required=True, help="plan identifier")
    session.add_argument("--site", required=True, help="collection site name")
    session.add_argument("--date", required=True, help="session date, YYYY-MM-DD")
    cli.add_datetime_argument(session, "--starts-at", required=True)
    cli.add_datetime_argument(session, "--ends-at", required=True)
    session.add_argument("--chairs", type=int, required=True)
    session.add_argument("--nurses", type=int, required=True)
    session.add_argument("--screeners", type=int, required=True)
    session.add_argument("--medical-officers", type=int, required=True)
    session.add_argument("--slot-minutes", type=int, default=15)
    session.add_argument("--overbook-percent", type=int, default=0)
    cli.add_notes_argument(session)
    book = commands.add_parser("book", help="book a donor into a session plan")
    book.add_argument("--id", required=True, help="appointment identifier")
    book.add_argument("--plan", required=True, help="session plan identifier")
    book.add_argument("--donor", required=True, help="registered donor identifier")
    book.add_argument("--kind", default="whole_blood",
                      help="whole_blood, double_red_cells, platelet_apheresis,"
                           " or plasma_apheresis")
    cli.add_datetime_argument(book, "--starts-at", required=True)
    cli.add_datetime_argument(book, "--booked-at")
    book.add_argument("--distance", default="unknown",
                      help="near, moderate, far, or unknown")
    book.add_argument("--reminder-channel", default="sms",
                      help="none, email, sms, phone, or post")
    book.add_argument("--waitlist", action="store_true",
                      help="waitlist instead of refusing when full")
    cli.add_notes_argument(book)
    listing = commands.add_parser("list", help="list appointments")
    listing.add_argument("--plan", default=None)
    listing.add_argument("--donor", default=None)
    listing.add_argument("--status", default=None)
    cli.add_page_arguments(listing)


def _session(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    plan = appt.SessionPlan(
        plan_id=args.id, site_name=args.site, session_date=parse_date(args.date, "date"),
        starts_at=parse_datetime(args.starts_at, "starts_at"),
        ends_at=parse_datetime(args.ends_at, "ends_at"), chairs=args.chairs,
        nurses=args.nurses, screeners=args.screeners,
        medical_officers=args.medical_officers, slot_minutes=args.slot_minutes,
        overbook_percent=args.overbook_percent, actor=args.actor, notes=args.notes)
    stored = AppointmentStore(store).create_plan(plan, actor=args.actor)
    whole = appt.session_capacity(stored, DonationType.WHOLE_BLOOD)
    text = (f"{stored.plan_id}: {stored.site_name} {stored.session_date.isoformat()}"
            f" {stored.starts_at:%H:%M}-{stored.ends_at:%H:%M},"
            f" {appt.capacity_places(stored)} places"
            f" (binding: {whole.binding_resource}),"
            f" limit {appt.booking_limit_places(stored)} with overbooking,"
            f" {len(appt.slot_starts(stored))} slots x {appt.slot_capacity(stored)} starts")
    return cli.emit(args, {"plan": _plan_payload(stored)}, text, out)


def _book(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = AppointmentStore(store).book(
        appointment_id=args.id, plan_id=args.plan, donor_id=args.donor,
        kind=DonationType.parse(args.kind),
        starts_at=parse_datetime(args.starts_at, "starts_at"),
        booked_at=cli.moment_or_now(args.booked_at, "booked_at"),
        distance_band=DistanceBand.parse(args.distance),
        reminder_channel=appt.ReminderChannel.parse(args.reminder_channel),
        allow_waitlist=args.waitlist, actor=args.actor, notes=args.notes)
    outcome = result.decision.outcome
    if result.appointment is not None:
        booked = result.appointment
        text = (f"{booked.appointment_id}: {outcome.value} {booked.donor_id}"
                f" {booked.kind.value} at {booked.starts_at.isoformat()},"
                f" no-show score {booked.no_show_score}"
                f" ({appt.NoShowBand.for_score(booked.no_show_score).value}),"
                f" {len(result.reminders)} reminders")
        if result.waitlist_position is not None:
            text += f", waitlist position {result.waitlist_position}"
    else:
        text = (f"{args.id}: refused for {args.donor}:"
                f" {', '.join(result.decision.reason_codes)}")
        if result.eligibility.reassess_on is not None:
            text += f" (reassess on {result.eligibility.reassess_on.isoformat()})"
    cli.emit(args, {"booking": _booking_payload(result)}, text, out)
    return 0 if result.confirmed else 1


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = appt.AppointmentStatus.parse(args.status) if args.status else None
    listed = AppointmentStore(store).list_appointments(
        plan_id=args.plan, donor_id=args.donor, status=status, **cli.page_kwargs(args))
    entries = [_appointment_payload(item) for item in listed]
    lines = [f"{item.appointment_id} {item.starts_at.isoformat()} {item.donor_id}"
             f" {item.kind.value} {item.status.value} score={item.no_show_score}"
             for item in listed]
    return cli.emit_listing(args, "appointments", entries, lines,
                            "no appointments", out=out)


AREA = cli.DbArea("appointments", register, cli.area_run(
    {"session": _session, "book": _book, "list": _list}, "appointments_command"))
