"""Platelet bacterial screening commands: sample, event, assess.

``sample`` inoculates a unit or pool (never before 24 hours post
collection), ``sibling`` registers a component from the same
donation, and ``event`` records the culture over time --
negative-to-date, a positive signal, Gram stain, organism,
confirmatory repeat, final negative -- moving quarantine, recall
and lookback dispositions with it. ``assess`` answers the live
verdict (exit 1 unless the unit is releasable), ``patient`` links a
transfused unit's patient organism for classification, and
``summary`` reports exact contamination rates per 10,000 (exit 1
while a positive awaits classification). Bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import bacterial as bac
from veinline.bacterial_store import BacterialStore
from veinline.cli import common as cli
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_datetime


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "bacterial-screening",
                                 "platelet bacterial screening cultures")
    sample = commands.add_parser("sample", help="sample a platelet unit or pool into bottles")
    sample.add_argument("sample_id")
    sample.add_argument("--unit", required=True, help="platelet unit or pool identifier")
    sample.add_argument("--donation", required=True, help="donation identifier")
    sample.add_argument("--kind", required=True,
                        help="apheresis, pool, or whole_blood_derived")
    for flag in ("collected", "sampled", "inoculated"):
        cli.add_datetime_argument(sample, f"--{flag}-at", required=True)
    sample.add_argument("--aerobic-ml", type=int, required=True, help="aerobic bottle volume, ml")
    sample.add_argument("--anaerobic-ml", type=int, default=0,
                        help="anaerobic bottle volume, ml; 0 means not inoculated")
    sample.add_argument("--temp-tenths", type=int, default=360,
                        help="incubation temperature, tenths of a degree C")
    cli.add_mutation_arguments(sample)
    sibling = commands.add_parser("sibling", help="register a same-donation component")
    sibling.add_argument("sample_id")
    sibling.add_argument("unit_id")
    sibling.add_argument("--donation", required=True, help="donation identifier")
    sibling.add_argument("--state", required=True,
                         help="in_stock, issued, transfused, discarded, or expired")
    sibling.add_argument("--hospital", default="", help="hospital holding it, if issued")
    cli.add_mutation_arguments(sibling)
    event = commands.add_parser(
        "event", help="record a culture event; exit 1 while positive or quarantined")
    event.add_argument("sample_id")
    event.add_argument("event_id")
    event.add_argument("--kind", required=True,
                       help="negative_to_date, positive_signal, gram_stain, "
                            "organism_identified, confirmatory_positive, "
                            "confirmatory_negative, or final_negative")
    event.add_argument("--bottle", default="none", help="aerobic, anaerobic, both, or none")
    cli.add_datetime_argument(event, "--occurred-at", required=True)
    event.add_argument("--organism", default="", help="organism identified, if any")
    event.add_argument("--gram", default="", help="Gram morphology, for gram_stain")
    cli.add_mutation_arguments(event)
    patient = commands.add_parser(
        "patient", help="link the transfused patient's organism; exit 1 if positive")
    patient.add_argument("sample_id")
    patient.add_argument("--organism", required=True, help="organism grown from the patient")
    cli.add_mutation_arguments(patient)
    assess = commands.add_parser(
        "assess", help="live verdict; exit 1 unless the unit is releasable")
    assess.add_argument("sample_id")
    cli.add_at_argument(assess)
    listing = commands.add_parser("list", help="list screening samples")
    listing.add_argument("--status", default=None, help="sample status filter")
    listing.add_argument("--unit", default=None, help="unit filter")
    listing.add_argument("--donation", default=None, help="donation filter")
    cli.add_page_arguments(listing)
    summary = commands.add_parser(
        "summary", help="exact contamination rates per 10,000; exit 1 if unclassified")
    cli.add_at_argument(summary)


def _sample_line(sample: bac.ScreeningSample) -> str:
    return (f"{sample.sample_id}\t{sample.unit_id}\t{sample.unit_kind.value}"
            f"\t{sample.total_volume_ml}ml {sample.bottles.value}\t{sample.status.value}"
            f"\t{sample.classification.value}")


def _assessment_payload(judged: bac.Assessment) -> dict[str, object]:
    return {"sample_id": judged.sample_id, "status": judged.status.value,
            "classification": judged.classification.value, "organism": judged.organism,
            "gram_result": judged.gram_result, "positive_bottles": list(judged.positive_bottles),
            "time_to_positivity_hours": cli.fraction_payload(judged.time_to_positivity_hours,
                                                             decimal=True),
            "incubation_hours": cli.fraction_payload(judged.incubation_hours, decimal=True),
            "releasable": judged.releasable, "unit_disposition": judged.unit_disposition.value,
            "sibling_actions": [{"unit_id": action.unit_id, "state": action.state.value,
                                 "disposition": action.disposition.value}
                                for action in judged.sibling_actions],
            "shelf_life": {"extended": judged.shelf.extended,
                           "shelf_days": judged.shelf.shelf_days,
                           "expires_at": judged.shelf.expires_at.isoformat(),
                           "reason_codes": list(judged.shelf.reason_codes)},
            "reason_codes": list(judged.reason_codes)}


def _assessment_text(judged: bac.Assessment) -> str:
    siblings = ",".join(f"{a.unit_id}:{a.disposition.value}" for a in judged.sibling_actions)
    return (f"{judged.sample_id}\t{judged.status.value}\t{judged.classification.value}"
            f"\t{judged.organism or '-'}\treleasable {judged.releasable}"
            f"\tunit {judged.unit_disposition.value}\tshelf {judged.shelf.shelf_days}d"
            f"\texpires {judged.shelf.expires_at.isoformat()}\tsiblings {siblings or '-'}")


def _verdict(args: argparse.Namespace, judged: bac.Assessment, out: TextIO) -> int:
    return cli.emit_verdict(args, {"assessment": _assessment_payload(judged)},
                            _assessment_text(judged), out, ok=judged.releasable)


def _sample(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    sample = bac.ScreeningSample(
        sample_id=args.sample_id, unit_id=args.unit, donation_id=args.donation,
        unit_kind=bac.UnitKind.parse(args.kind),
        collected_at=parse_datetime(args.collected_at, "collected_at"),
        sampled_at=parse_datetime(args.sampled_at, "sampled_at"),
        inoculated_at=parse_datetime(args.inoculated_at, "inoculated_at"),
        aerobic_volume_ml=args.aerobic_ml, anaerobic_volume_ml=args.anaerobic_ml,
        incubation_temp_tenths_c=args.temp_tenths, actor=args.actor, notes=args.notes)
    stored = BacterialStore(store).record_sample(sample, at=cli.at_moment(args),
                                                 actor=args.actor)
    return cli.emit(args, {"sample": render_values(stored)}, _sample_line(stored), out)


def _sibling(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    sibling = bac.SiblingUnit(sample_id=args.sample_id, unit_id=args.unit_id,
                              donation_id=args.donation,
                              state=bac.SiblingState.parse(args.state),
                              hospital_id=args.hospital, actor=args.actor, notes=args.notes)
    stored = BacterialStore(store).add_sibling(sibling, at=cli.at_moment(args),
                                               actor=args.actor)
    text = (f"{stored.sample_id}\t{stored.unit_id}\t{stored.state.value}"
            f"\t{stored.disposition.value}")
    held = stored.disposition in {bac.Disposition.QUARANTINE, bac.Disposition.DISCARD,
                                  bac.Disposition.RECALL_NOTICE,
                                  bac.Disposition.LOOKBACK_REFERRAL}
    return cli.emit_verdict(args, {"sibling": render_values(stored)}, text, out, ok=not held)


def _event(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = BacterialStore(store)
    event = bac.CultureEvent(
        event_id=args.event_id, sample_id=args.sample_id,
        kind=bac.EventKind.parse(args.kind), bottle=bac.Bottle.parse(args.bottle),
        occurred_at=parse_datetime(args.occurred_at, "occurred_at"),
        organism=args.organism, gram_result=args.gram, actor=args.actor, notes=args.notes)
    area.add_event(event, at=cli.at_moment(args), actor=args.actor)
    return _verdict(args, area.assessment(args.sample_id,
                                          at=max(cli.at_moment(args), event.occurred_at)), out)


def _patient(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    judged = BacterialStore(store).link_patient(args.sample_id, args.organism,
                                                at=cli.at_moment(args), actor=args.actor)
    return _verdict(args, judged, out)


def _assess(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _verdict(args, BacterialStore(store).assessment(args.sample_id,
                                                           at=cli.at_moment(args)), out)


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    samples = BacterialStore(store).list_samples(
        status=cli.parse_or_none(bac.SampleStatus, args.status), unit_id=args.unit,
        donation_id=args.donation, **cli.page_kwargs(args))
    return cli.emit_records(args, "samples", samples, _sample_line, "no samples", out=out)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    judged = BacterialStore(store).summary()
    payload: dict[str, object] = {
        "screened": judged.screened, "initial_positive": judged.initial_positive,
        "true_positive": judged.true_positive, "false_positive": judged.false_positive,
        "indeterminate": judged.indeterminate, "pending_positive": judged.pending_positive,
        "final_negative": judged.final_negative,
        "initial_rate_per_10000": cli.fraction_payload(judged.initial_rate_per_10000,
                                                       decimal=True),
        "true_rate_per_10000": cli.fraction_payload(judged.true_rate_per_10000, decimal=True),
        "false_rate_per_10000": cli.fraction_payload(judged.false_rate_per_10000, decimal=True),
        "organism_counts": [{"organism": name, "count": count}
                            for name, count in judged.organism_counts]}
    rate = judged.true_rate_per_10000
    text = (f"screened {judged.screened}\tinitial positive {judged.initial_positive}"
            f"\ttrue {judged.true_positive}\tfalse {judged.false_positive}"
            f"\tindeterminate {judged.indeterminate}\tpending {judged.pending_positive}"
            f"\ttrue rate per 10000 {rate if rate is not None else '-'}")
    return cli.emit_verdict(args, payload, text, out,
                            ok=not (judged.pending_positive or judged.indeterminate))


AREA = cli.DbArea("bacterial-screening", register, cli.area_run(
    {"sample": _sample, "sibling": _sibling, "event": _event, "patient": _patient,
     "assess": _assess, "list": _list, "summary": _summary},
    "bacterial-screening_command"))
