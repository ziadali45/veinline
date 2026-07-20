"""Hospital service level agreement commands.

``measure`` records its verdict either way: a breached period
prints the full payload (exact rates, shortfalls, breach codes,
service credit in minor units) and exits 1, so scripts can alert
on the code while the evidence stays on record. ``scorecard``
exits 1 while any agreement that month is breached, unmeasured,
or saw no activity. Unusable input is exit 2; a state conflict
(overlapping agreement, duplicate measurement) is exit 1 via the
typed error codes.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import sla
from veinline.billing import format_money
from veinline.cli import common as cli
from veinline.orders import Urgency
from veinline.records import render_values
from veinline.sla_store import SlaStore
from veinline.store import Store
from veinline.timeutil import parse_date, parse_date_or_none


def _entry(record: object, **extra: object) -> dict[str, object]:
    """One record as a JSON entry with derived fields merged in."""
    return render_values(record, storage=False, **extra)


def _definition_entry(definition: sla.SlaDefinition) -> dict[str, object]:
    return _entry(
        definition,
        delivery_minutes={urgency.value: definition.delivery_minutes(urgency)
                          for urgency in Urgency},
        fill_rate_target_payload=cli.decimal_fraction_payload(definition.fill_rate_target),
        on_time_target_payload=cli.decimal_fraction_payload(definition.on_time_target),
        monthly_fee=format_money(definition.monthly_fee_minor))


def _define(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    definition = SlaStore(store).define(sla.SlaDefinition(
        sla_id=args.id, hospital_id=args.hospital, contract_id=args.contract,
        effective_from=parse_date(args.effective_from, "effective-from"),
        effective_to=parse_date_or_none(args.effective_to, "effective-to"),
        emergency_minutes=args.emergency_minutes, urgent_minutes=args.urgent_minutes,
        routine_minutes=args.routine_minutes,
        fill_rate_target=cli.percent_fraction(args.fill_rate_target, "fill_rate_target"),
        on_time_target=cli.percent_fraction(args.on_time_target, "on_time_target"),
        monthly_fee_minor=args.monthly_fee_minor,
        fill_credit_percent=args.fill_credit_percent,
        on_time_credit_percent=args.on_time_credit_percent,
        emergency_credit_percent=args.emergency_credit_percent,
        credit_cap_percent=args.credit_cap_percent, actor="", notes=args.notes),
        actor=args.actor)
    text = (f"{definition.sla_id}\t{definition.hospital_id}\t{definition.contract_id}"
            f"\temergency {definition.emergency_minutes}m"
            f"\turgent {definition.urgent_minutes}m"
            f"\troutine {definition.routine_minutes}m"
            f"\tfill target {definition.fill_rate_target}"
            f"\ton-time target {definition.on_time_target}"
            f"\tfee {format_money(definition.monthly_fee_minor)}")
    return cli.emit(args, {"sla": _definition_entry(definition)}, text, out)


def _rate_payloads(fill_rate: object, on_time_rate: object) -> dict[str, object]:
    """Exact rate payloads with decimals, spelled once per entry."""
    return {"fill_rate_payload": cli.decimal_fraction_payload(fill_rate),  # type: ignore[arg-type]
            "on_time_rate_payload": cli.decimal_fraction_payload(on_time_rate)}  # type: ignore[arg-type]


def _urgency_entry(row: sla.UrgencyMeasurement) -> dict[str, object]:
    return {**_entry(row, mean_delivery_payload=cli.decimal_fraction_payload(
            row.mean_delivery_minutes)),
        **_rate_payloads(row.fill_rate, row.on_time_rate)}


def _measurement_entry(store: Store, record: sla.SlaMeasurement) -> dict[str, object]:
    definition = SlaStore(store).get_definition(record.sla_id)
    breakdown = sla.credit_breakdown(definition, record.breach_codes)
    return {**_entry(
        record, breached=record.breached, credit=format_money(record.credit_minor),
        by_urgency=[_urgency_entry(row)
                    for row in SlaStore(store).urgency_rows(record.measurement_id)]),
        **_rate_payloads(record.fill_rate, record.on_time_rate),
        "credit_breakdown": [_entry(line) for line in breakdown.lines],
        "credit_earned_minor": breakdown.earned_minor,
        "credit_cap_minor": breakdown.cap_minor,
        "credit_capped": breakdown.capped}


def _measure(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = SlaStore(store).measure(
        args.id, args.sla, parse_date(args.period_start, "period-start"),
        parse_date(args.period_end, "period-end"),
        cli.moment_or_now(args.measured_at, "measured_at"),
        actor=args.actor, notes=args.notes)
    codes = f"\t{', '.join(record.breach_codes)}" if record.breach_codes else ""
    text = (f"{record.measurement_id}\t{record.sla_id}\t{record.hospital_id}"
            f"\t{record.period_start.isoformat()}..{record.period_end.isoformat()}"
            f"\t{record.status.value}\t{record.orders_count} orders"
            f"\tfill {record.fill_rate}\ton-time {record.on_time_rate}"
            f"\tcredit {format_money(record.credit_minor)}{codes}")
    cli.emit(args, {"measurement": _measurement_entry(store, record)}, text, out)
    return 1 if record.status is sla.SlaStatus.BREACHED else 0


def _scorecard(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    month_start, month_end = sla.parse_month(args.month)
    card = SlaStore(store).scorecard(args.hospital, month_start, month_end)
    entries = [{**_entry(entry, credit=format_money(entry.credit_minor)),
                **_rate_payloads(entry.fill_rate, entry.on_time_rate)}
               for entry in card.entries]
    payload: dict[str, object] = {
        "hospital_id": card.hospital_id, "month_start": month_start.isoformat(),
        "month_end": month_end.isoformat(), "entries": entries,
        "count": len(entries), "measured_count": card.measured_count,
        "compliant_count": card.compliant_count, "breached_count": card.breached_count,
        "missing_count": card.missing_count,
        "total_credit_minor": card.total_credit_minor,
        "total_credit": format_money(card.total_credit_minor),
        "previous_credit_minor": card.previous_credit_minor,
        "credit_delta_minor": card.credit_delta_minor,
        "needs_attention": card.needs_attention}
    lines = []
    for entry in card.entries:
        status = entry.status.value if entry.status else "unmeasured"
        codes = f"\t{', '.join(entry.reason_codes)}" if entry.reason_codes else ""
        lines.append(f"{entry.sla_id}\t{entry.contract_id}\t{status}"
                     f"\tfill {entry.fill_rate} (target {entry.fill_rate_target})"
                     f"\ton-time {entry.on_time_rate} (target {entry.on_time_target})"
                     f"\tcredit {format_money(entry.credit_minor)}{codes}")
    return cli.emit_verdict(args, payload, "\n".join(lines) or "no sla held that month", out,
                            ok=not (card.needs_attention))


def _at_risk(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.moment_or_now(args.at, "at")
    definition, chase = SlaStore(store).at_risk(
        args.hospital, at, within_minutes=args.within_minutes)
    entries = [{**_entry(item, remaining_units=item.remaining_units,
                         overdue=item.overdue),
                "minutes_to_deadline_payload": cli.decimal_fraction_payload(
                    item.minutes_to_deadline)} for item in chase]
    payload = {"hospital_id": args.hospital, "sla_id": definition.sla_id,
               "at": at.isoformat(), "within_minutes": args.within_minutes,
               "orders": entries, "count": len(entries),
               "overdue_count": sum(1 for item in chase if item.overdue),
               "needs_attention": bool(chase)}
    lines = [f"{item.order_id}\t{item.urgency.value}"
             f"\tdeadline {item.deadline.isoformat()}"
             f"\t{item.minutes_to_deadline} minutes"
             f"\t{item.remaining_units} units remaining"
             + ("\toverdue" if item.overdue else "") for item in chase]
    return cli.emit_verdict(args, payload, "\n".join(lines) or "no orders at risk", out,
                            ok=not (chase))


def _register_define(sub: cli.SubParsers) -> None:
    define = sub.add_parser("define", help="define a hospital service level agreement")
    define.add_argument("--id", required=True)
    define.add_argument("--hospital", required=True)
    define.add_argument("--contract", required=True)
    define.add_argument("--effective-from", required=True, help="YYYY-MM-DD")
    define.add_argument("--effective-to", default=None, help="YYYY-MM-DD")
    for flag in ("--emergency-minutes", "--urgent-minutes", "--routine-minutes"):
        define.add_argument(flag, type=int, required=True)
    define.add_argument("--fill-rate-target", required=True, help="percent, e.g. 95")
    define.add_argument("--on-time-target", required=True, help="percent, e.g. 90")
    define.add_argument("--monthly-fee-minor", type=int, required=True)
    for flag, default in (("--fill-credit-percent", 5), ("--on-time-credit-percent", 5),
                          ("--emergency-credit-percent", 10),
                          ("--credit-cap-percent", 25)):
        define.add_argument(flag, type=int, default=default)
    cli.add_notes_argument(define)


def _register_measure(sub: cli.SubParsers) -> None:
    measure = sub.add_parser("measure", help="measure a closed period against an sla")
    measure.add_argument("--id", required=True)
    measure.add_argument("--sla", required=True)
    measure.add_argument("--period-start", required=True, help="YYYY-MM-DD")
    measure.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    cli.add_datetime_argument(measure, "--measured-at")
    cli.add_notes_argument(measure)


def register_sla(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("sla", help="hospital service level agreements")
    commands = parser.add_subparsers(dest="sla_command", required=True)
    _register_define(commands)
    _register_measure(commands)
    scorecard = commands.add_parser("scorecard", help="monthly sla scorecard")
    scorecard.add_argument("--hospital", required=True)
    scorecard.add_argument("--month", required=True, help="YYYY-MM")
    at_risk = commands.add_parser("at-risk", help="open orders nearing their deadline")
    at_risk.add_argument("--hospital", required=True)
    cli.add_at_argument(at_risk)
    at_risk.add_argument("--within-minutes", type=int, default=1440)


_HANDLERS = {"define": _define, "measure": _measure, "scorecard": _scorecard,
             "at-risk": _at_risk}

AREA = cli.DbArea("sla", register_sla, cli.area_run(_HANDLERS, "sla_command"))
