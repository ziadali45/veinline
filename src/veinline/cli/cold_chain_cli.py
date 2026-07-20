"""Cold-chain qualification commands.

``qualify`` and ``mapping`` record their verdict either way: a failed
qualification or mapping study prints the full payload (reason codes,
exact statistics, degree-hours) and exits 1, so scripts can alert on
the code while the evidence stays on record. ``summary`` exits 1
while any storage asset is unqualified, overdue, or due soon.
Unusable input is exit 2; a state conflict (missing prerequisite,
duplicate identifier) is exit 1 via the typed error codes.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import cold_chain as cc
from veinline.blood import ComponentType
from veinline.cli import common as cli
from veinline.cold_chain_store import ColdChainStore, QualificationStanding
from veinline.failures import reject
from veinline.records import render_values
from veinline.store import Store


def _parse_checks(text: str) -> tuple[tuple[str, cc.CheckResult], ...]:
    checks: list[tuple[str, cc.CheckResult]] = []
    for part in text.split(","):
        item, colon, result = part.partition(":")
        if not colon or not item.strip() or not result.strip():
            reject(f"check {part!r} is not spelled item:pass or item:fail", "bad_checks")
        checks.append((item.strip(), cc.CheckResult.parse(result)))
    return tuple(checks)


def _parse_probe(text: str) -> cc.ProbeSeries:
    probe_id, colon, readings = text.partition(":")
    if not colon or not probe_id.strip() or not readings.strip():
        reject(f"probe {text!r} is not spelled PROBE:reading,reading,...", "bad_probe")
    values = tuple(cli.exact_fraction(part, "reading") for part in readings.split(","))
    return cc.ProbeSeries(probe_id.strip(), values)


def _emit_verdict(args: argparse.Namespace, payload: dict[str, object], text: str,
                  out: TextIO, *, outcome: cc.QualificationOutcome,
                  reason_codes: tuple[str, ...]) -> int:
    """Print a recorded verdict in full; exit 1 when it failed."""
    suffix = f"\t{', '.join(reason_codes)}" if reason_codes else ""
    return cli.emit_verdict(args, payload, text + suffix, out,
                            ok=outcome is cc.QualificationOutcome.QUALIFIED)


def _qualification_entry(record: cc.Qualification) -> dict[str, object]:
    band_low, band_high = cc.band_for(record.component_type)
    return render_values(
        record, qualified=record.outcome is cc.QualificationOutcome.QUALIFIED,
        band_celsius=[str(band_low), str(band_high)],
        alarm_low_margin_celsius=str(record.alarm_low_celsius - band_low),
        alarm_high_margin_celsius=str(band_high - record.alarm_high_celsius))


def _qualify(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = ColdChainStore(store).qualify(
        args.id, args.equipment, ComponentType.parse(args.component_type),
        cc.QualificationStage.parse(args.stage),
        cli.moment_or_now(args.performed_at, "performed_at"),
        checks=_parse_checks(args.checks),
        setpoint=cli.exact_fraction(args.setpoint, "setpoint"),
        alarm_low=cli.exact_fraction(args.alarm_low, "alarm_low"),
        alarm_high=cli.exact_fraction(args.alarm_high, "alarm_high"),
        delay_minutes=args.alarm_delay_minutes, actor=args.actor, notes=args.notes)
    due = f"\trequalify by {record.next_due_on.isoformat()}" if record.next_due_on else ""
    text = (f"{record.qualification_id}\t{record.equipment_id}\t{record.stage.value}"
            f"\t{record.component_type.value}\t{record.outcome.value}"
            f"\t{record.checks_passed}/{record.checks_total} checks{due}")
    return _emit_verdict(args, {"qualification": _qualification_entry(record)}, text, out,
                         outcome=record.outcome, reason_codes=record.reason_codes)


def _mapping_entry(store: Store, record: cc.MappingStudy) -> dict[str, object]:
    probes = [render_values(probe) for probe in ColdChainStore(store).probes_for(
        record.mapping_id)]
    return render_values(
        record, qualified=record.outcome is cc.QualificationOutcome.QUALIFIED,
        degree_hours_total=str(record.degree_hours_above + record.degree_hours_below),
        degree_hour_budget=str(cc.DEGREE_HOUR_BUDGETS[record.component_type]),
        probes=probes)


def _mapping(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    record = ColdChainStore(store).record_mapping(
        args.id, args.equipment, ComponentType.parse(args.component_type),
        cli.moment_or_now(args.started_at, "started_at"),
        series=tuple(_parse_probe(text) for text in args.probe),
        interval_minutes=args.interval_minutes, actor=args.actor, notes=args.notes)
    text = (f"{record.mapping_id}\t{record.equipment_id}\t{record.component_type.value}"
            f"\t{record.outcome.value}\thot {record.hot_probe}\tcold {record.cold_probe}"
            f"\tuniformity {record.uniformity_celsius} C"
            f"\tMKT {record.mean_kinetic_temperature_celsius:.2f} C"
            f"\tdegree-hours {record.degree_hours_above + record.degree_hours_below}"
            f"\t{record.disposition.value}")
    return _emit_verdict(args, {"mapping": _mapping_entry(store, record)}, text, out,
                         outcome=record.outcome, reason_codes=record.reason_codes)


def _standing_entry(standing: QualificationStanding) -> dict[str, object]:
    return {"equipment_id": standing.equipment_id, "kind": standing.kind.value,
            "component_type": (standing.component_type.value
                               if standing.component_type else None),
            "stages": dict(standing.stage_outcomes), "qualified": standing.qualified,
            "reason_codes": list(standing.reason_codes),
            "next_due_on": cli.iso_or_none(standing.next_due_on),
            "due_soon": standing.due_soon,
            "latest_mapping_outcome": standing.latest_mapping_outcome,
            "latest_disposition": standing.latest_disposition}


def _standing_line(standing: QualificationStanding) -> str:
    component = standing.component_type.value if standing.component_type else "-"
    state = "qualified" if standing.qualified else "not qualified"
    reasons = f"\t{', '.join(standing.reason_codes)}" if standing.reason_codes else ""
    due = f"\trequalify by {standing.next_due_on.isoformat()}" if standing.next_due_on else ""
    soon = "\tdue soon" if standing.due_soon else ""
    return (f"{standing.equipment_id}\t{standing.kind.value}\t{component}\t{state}"
            f"{reasons}{due}{soon}")


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = cli.on_date(args)
    summary = ColdChainStore(store).summary(on)
    standings = [item for item in summary.standings
                 if args.equipment is None or item.equipment_id == args.equipment]
    needs_attention = any(not item.qualified or item.due_soon for item in standings)
    payload: dict[str, object] = {
        "on": on.isoformat(),
        "standings": [_standing_entry(item) for item in standings],
        "count": len(standings),
        "qualified_count": sum(1 for item in standings if item.qualified),
        "overdue_count": sum(1 for item in standings
                             if "requalification_overdue" in item.reason_codes),
        "needs_attention": needs_attention}
    lines = [_standing_line(item) for item in standings]
    return cli.emit_verdict(args, payload,
                            "\n".join(lines) or "no storage equipment registered", out,
                            ok=not (needs_attention))


def _register_qualify(sub: cli.SubParsers) -> None:
    qualify = sub.add_parser("qualify", help="record an IQ/OQ/PQ protocol run")
    qualify.add_argument("--id", required=True)
    qualify.add_argument("--equipment", required=True)
    cli.add_component_type_argument(qualify, required=True)
    qualify.add_argument("--stage", required=True, help="iq, oq, or pq")
    cli.add_datetime_argument(qualify, "--performed-at")
    qualify.add_argument("--checks", required=True,
                         help="comma-separated item:pass/item:fail protocol checks")
    qualify.add_argument("--setpoint", required=True, help="exact Celsius, e.g. 4 or 7/2")
    qualify.add_argument("--alarm-low", required=True, help="exact Celsius")
    qualify.add_argument("--alarm-high", required=True, help="exact Celsius")
    qualify.add_argument("--alarm-delay-minutes", type=int, required=True)
    cli.add_notes_argument(qualify)


def _register_mapping(sub: cli.SubParsers) -> None:
    mapping = sub.add_parser("mapping", help="record a temperature mapping study")
    mapping.add_argument("--id", required=True)
    mapping.add_argument("--equipment", required=True)
    cli.add_component_type_argument(mapping, required=True)
    cli.add_datetime_argument(mapping, "--started-at")
    mapping.add_argument("--interval-minutes", type=int, required=True)
    mapping.add_argument("--probe", action="append", required=True,
                         help="PROBE:reading,reading,... exact Celsius; repeat per probe")
    cli.add_notes_argument(mapping)


def register_cold_chain(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("cold-chain",
                            help="storage equipment qualification and mapping")
    cold_chain = parser.add_subparsers(dest="cold_chain_command", required=True)
    _register_qualify(cold_chain)
    _register_mapping(cold_chain)
    summary = cold_chain.add_parser("summary", help="qualification standing per asset")
    summary.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    summary.add_argument("--equipment", default=None, help="one asset only")


_HANDLERS = {"qualify": _qualify, "mapping": _mapping, "summary": _summary}

AREA = cli.DbArea("cold-chain", register_cold_chain,
                  cli.area_run(_HANDLERS, "cold_chain_command"))
