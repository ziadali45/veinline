"""Custody commands: register, transfer, receive, accept, timeline.

Exit 1 carries the full payload whenever the answer is a rejection
or a custody gap -- accepting a sample that fails its criteria,
showing a timeline with an unaccounted interval or a rejected
sample, listing rejected samples -- so scripts can branch on the
code and still read why. Unusable input exits 2 as everywhere else.
Volumes and temperatures are exact decimals; transit times, gaps,
and shortfalls print as exact fractions beside rounded decimals.
"""

from __future__ import annotations

import argparse
from decimal import Decimal
from typing import TextIO

from veinline import custody
from veinline.cli import common as cli
from veinline.custody_store import AcceptanceOutcome, CustodyStore, SampleTimeline
from veinline.lab_qc import decimal_text, parse_qc_decimal
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_datetime


def _sample_payload(sample: custody.LabSample) -> dict[str, object]:
    return render_values(sample, volume_ml=decimal_text(sample.volume_ml),
                         rejection_reasons=list(sample.rejection_reasons))


def _sample_line(sample: custody.LabSample) -> str:
    line = (f"{sample.sample_id}\t{sample.sample_type.value}\t{sample.source_ref}"
            f"\t{sample.status.value}\t{decimal_text(sample.volume_ml)}ml"
            f"\t{sample.container.value}\tcollected {sample.collected_at.isoformat()}"
            f" by {sample.collected_by}")
    if sample.parent_sample_id:
        line += f"\taliquot of {sample.parent_sample_id}"
    if sample.rejection_reasons:
        line += f"\trejected: {','.join(sample.rejection_reasons)}"
    if sample.retain_until:
        line += f"\tretain until {sample.retain_until.isoformat()}"
    return line


def _transfer_payload(transfer: custody.CustodyTransfer) -> dict[str, object]:
    temperature = transfer.temperature_celsius
    return render_values(
        transfer, temperature_celsius=(decimal_text(temperature)
                                       if temperature is not None else None))


def _transfer_line(transfer: custody.CustodyTransfer) -> str:
    received = (f"received {transfer.received_at.isoformat()}"
                if transfer.received_at else "open")
    flags = [name for name, seen in (("haemolysed", transfer.haemolysed),
                                     ("clotted", transfer.clotted),
                                     ("mislabelled", transfer.mislabelled)) if seen]
    line = (f"{transfer.transfer_id}\t{transfer.from_holder} -> {transfer.to_holder}"
            f"\tdispatched {transfer.dispatched_at.isoformat()}\t{received}")
    if flags:
        line += f"\t{','.join(flags)}"
    if transfer.temperature_celsius is not None:
        line += f"\t{decimal_text(transfer.temperature_celsius)}C"
    return line


def _decision_payload(outcome: AcceptanceOutcome) -> dict[str, object]:
    decision = outcome.decision
    return {"sample": _sample_payload(outcome.sample),
            "accepted": decision.accepted,
            "reason_codes": list(decision.reason_codes),
            "transit_minutes": cli.fraction_payload(decision.transit_minutes, decimal=True),
            "transit_deadline": decision.transit_deadline.isoformat(),
            "volume_shortfall_ml": cli.fraction_payload(decision.volume_shortfall_ml,
                                                        decimal=True),
            "temperature_deviation_celsius": cli.fraction_payload(
                decision.temperature_deviation_celsius, decimal=True)}


def _add_condition_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--haemolysed", action="store_true")
    parser.add_argument("--clotted", action="store_true")
    parser.add_argument("--mislabelled", action="store_true")
    parser.add_argument("--temperature-celsius", default=None,
                        help="exact decimal receipt temperature")


def _condition(args: argparse.Namespace) -> custody.SampleCondition:
    return custody.SampleCondition(args.haemolysed, args.clotted, args.mislabelled)


def _temperature(args: argparse.Namespace) -> Decimal | None:
    if args.temperature_celsius is None:
        return None
    return parse_qc_decimal(args.temperature_celsius, "temperature_celsius")


def register(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("custody", help="laboratory sample chain of custody")
    commands = parser.add_subparsers(dest="custody_command", required=True)
    add = commands.add_parser("register", help="register a laboratory sample")
    add.add_argument("--id", required=True, help="unique sample identifier")
    add.add_argument("--type", required=True,
                     help="edta_whole_blood, citrate_plasma, serum, heparin_plasma,"
                          " or cord_blood")
    add.add_argument("--source-ref", required=True,
                     help="opaque source reference, never a name")
    cli.add_datetime_argument(add, "--collected-at", required=True)
    add.add_argument("--collected-by", required=True)
    add.add_argument("--container", required=True,
                     help="edta_tube, citrate_tube, serum_tube, heparin_tube,"
                          " or plain_bottle")
    add.add_argument("--volume-ml", required=True, help="exact decimal millilitres")
    cli.add_notes_argument(add)
    transfer = commands.add_parser("transfer", help="dispatch a sample to a new holder")
    transfer.add_argument("sample_id")
    transfer.add_argument("--id", required=True, help="unique transfer identifier")
    transfer.add_argument("--from", dest="from_holder", required=True)
    transfer.add_argument("--to", dest="to_holder", required=True)
    cli.add_datetime_argument(transfer, "--dispatched-at", required=True)
    cli.add_notes_argument(transfer)
    receive = commands.add_parser("receive", help="receive an open transfer")
    receive.add_argument("transfer_id")
    cli.add_at_argument(receive)
    _add_condition_arguments(receive)
    accept = commands.add_parser("accept",
                                 help="accept or reject a sample; exit 1 if rejected")
    accept.add_argument("sample_id")
    cli.add_at_argument(accept)
    _add_condition_arguments(accept)
    _register_reads(commands)


def _register_reads(commands: cli.SubParsers) -> None:
    timeline = commands.add_parser(
        "timeline", help="sample chain and gaps; exit 1 if rejected or gapped")
    timeline.add_argument("sample_id")
    cli.add_at_argument(timeline)
    aliquot = commands.add_parser("aliquot", help="derive an aliquot from a sample")
    aliquot.add_argument("sample_id")
    aliquot.add_argument("--id", required=True, help="unique aliquot identifier")
    aliquot.add_argument("--volume-ml", required=True, help="exact decimal millilitres")
    aliquot.add_argument("--container", default="plain_bottle")
    cli.add_at_argument(aliquot)
    rejected = commands.add_parser("rejected",
                                   help="list rejected samples; exit 1 if any")
    cli.add_page_arguments(rejected)
    due = commands.add_parser("retention-due", help="samples past retention deadline")
    cli.add_at_argument(due)
    cli.add_page_arguments(due)
    dispose = commands.add_parser("dispose", help="dispose of a retained sample")
    dispose.add_argument("sample_id")
    dispose.add_argument("--method", required=True)
    cli.add_at_argument(dispose)


def _register(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    sample = custody.LabSample(
        args.id, custody.SampleType.parse(args.type), args.source_ref,
        parse_datetime(args.collected_at, "collected-at"), args.collected_by,
        custody.Container.parse(args.container),
        parse_qc_decimal(args.volume_ml, "volume_ml"), notes=args.notes)
    stored = CustodyStore(store).register_sample(sample, actor=args.actor)
    cli.emit(args, {"sample": _sample_payload(stored)}, _sample_line(stored), out)
    return 0


def _transfer(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    transfer = custody.CustodyTransfer(
        args.id, args.sample_id, args.from_holder, args.to_holder,
        parse_datetime(args.dispatched_at, "dispatched-at"), notes=args.notes)
    stored = CustodyStore(store).dispatch(transfer, actor=args.actor)
    cli.emit(args, {"transfer": _transfer_payload(stored)}, _transfer_line(stored), out)
    return 0


def _receive(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    stored = CustodyStore(store).receive(
        args.transfer_id, received_at=cli.at_moment(args), condition=_condition(args),
        temperature_celsius=_temperature(args), actor=args.actor)
    cli.emit(args, {"transfer": _transfer_payload(stored)}, _transfer_line(stored), out)
    return 0


def _accept(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = CustodyStore(store).decide(
        args.sample_id, condition=_condition(args),
        temperature_celsius=_temperature(args), actor=args.actor, at=cli.at_moment(args))
    decision = outcome.decision
    verdict = "accepted" if decision.accepted else (
        f"rejected: {','.join(decision.reason_codes)}")
    cli.log.info("custody.decided", sample_id=args.sample_id,
                 accepted=decision.accepted, actor=args.actor)
    cli.emit(args, _decision_payload(outcome),
             f"{_sample_line(outcome.sample)}\t{verdict}", out)
    return 0 if decision.accepted else 1


def _gap_payload(gap: custody.CustodyGap) -> dict[str, object]:
    return {**render_values(gap),
            "minutes": cli.fraction_payload(gap.minutes, decimal=True)}


def _timeline_payload(timeline: SampleTimeline) -> dict[str, object]:
    return {"sample": _sample_payload(timeline.sample), "holder": timeline.holder,
            "transfers": [_transfer_payload(entry) for entry in timeline.transfers],
            "aliquots": [_sample_payload(entry) for entry in timeline.aliquots],
            "gaps": [_gap_payload(entry) for entry in timeline.gaps]}


def _timeline(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    as_of = cli.moment_or_now(args.at, "at") if args.at else None
    timeline = CustodyStore(store).timeline(args.sample_id, as_of=as_of)
    lines = [_sample_line(timeline.sample), f"holder	{timeline.holder}"]
    lines += [_transfer_line(entry) for entry in timeline.transfers]
    lines += [_sample_line(entry) for entry in timeline.aliquots]
    for gap in timeline.gaps:
        minutes = cli.fraction_payload(gap.minutes, decimal=True)
        lines.append(f"gap	{gap.reason}	{gap.start_at.isoformat()}"
                     f" -> {gap.end_at.isoformat()}"
                     f"	{minutes['decimal'] if minutes else '0'}min"
                     f"	expected {gap.expected_holder}"
                     f" recorded {gap.recorded_holder or '-'}")
    cli.emit(args, _timeline_payload(timeline), "\n".join(lines), out)
    rejected = timeline.sample.status is custody.SampleStatus.REJECTED
    return 1 if rejected or timeline.gaps else 0


def _aliquot(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    child = CustodyStore(store).derive_aliquot(
        args.sample_id, args.id, parse_qc_decimal(args.volume_ml, "volume_ml"),
        custody.Container.parse(args.container), actor=args.actor,
        at=cli.at_moment(args))
    cli.emit(args, {"sample": _sample_payload(child)}, _sample_line(child), out)
    return 0


def _rejected(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    samples = CustodyStore(store).list_rejected(**cli.page_kwargs(args))
    cli.emit_listing(args, "rejected", [_sample_payload(entry) for entry in samples],
                     [_sample_line(entry) for entry in samples],
                     "no rejected samples", out=out)
    return 1 if samples else 0


def _retention_due(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    samples = CustodyStore(store).retention_due(cli.at_moment(args),
                                                **cli.page_kwargs(args))
    cli.emit_listing(args, "retention_due",
                     [_sample_payload(entry) for entry in samples],
                     [_sample_line(entry) for entry in samples],
                     "no samples past retention", out=out)
    return 0


def _dispose(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    sample = CustodyStore(store).dispose(args.sample_id, method=args.method,
                                         actor=args.actor, at=cli.at_moment(args))
    cli.emit(args, {"sample": _sample_payload(sample)}, _sample_line(sample), out)
    return 0


AREA = cli.DbArea("custody", register, cli.area_run(
    {"register": _register, "transfer": _transfer, "receive": _receive,
     "accept": _accept, "timeline": _timeline, "aliquot": _aliquot,
     "rejected": _rejected, "retention-due": _retention_due,
     "dispose": _dispose}, "custody_command"))
