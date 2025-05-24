"""EQA commands: schemes, distributions, samples, results, performance.

Exit 1 carries the full payload whenever an answer is questionable
or unsatisfactory -- recording a scored poor result, listing results
that include one, evaluating a round with one, assigning a sample
whose results score poor, showing such a distribution, or a
performance summary containing one -- so scripts can branch on the
code and still read why. Unusable input exits 2 as everywhere else.
Numbers are exact: decimals print as decimal text and z-scores,
biases, and rates as an exact fraction beside a rounded decimal.
"""

from __future__ import annotations

import argparse
from datetime import date
from typing import TextIO

from veinline import eqa
from veinline.cli import common as cli
from veinline.eqa_store import DistributionSummary, EqaStore
from veinline.lab_qc import decimal_text, parse_qc_decimal
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_date_or_none, utc_now


def _scheme_line(scheme: eqa.EqaScheme) -> str:
    return (f"{scheme.scheme_id}\t{scheme.provider}\t{scheme.discipline.value}"
            f"\t{scheme.name}\t{scheme.distributions_per_year}/year"
            f"\tenrolled {scheme.enrolled_on.isoformat()}")


def _distribution_payload(distribution: eqa.EqaDistribution,
                          on: date | None = None) -> dict[str, object]:
    payload = render_values(distribution)
    if on is not None:
        payload["overdue"] = distribution.is_overdue(on)
    return payload


def _distribution_line(distribution: eqa.EqaDistribution, on: date) -> str:
    overdue = "\toverdue" if distribution.is_overdue(on) else ""
    return (f"{distribution.distribution_id}\t{distribution.scheme_id}"
            f"\t{distribution.reference}\t{distribution.status.value}"
            f"\tissued {distribution.issued_on.isoformat()}"
            f"\tcloses {distribution.closes_on.isoformat()}{overdue}")


def _sample_payload(sample: eqa.EqaSample) -> dict[str, object]:
    return render_values(
        sample,
        assigned_value=(decimal_text(sample.assigned_value)
                        if sample.assigned_value is not None else None),
        assigned_sd=(decimal_text(sample.assigned_sd)
                     if sample.assigned_sd is not None else None))


def _sample_line(sample: eqa.EqaSample) -> str:
    assigned = (f"assigned {decimal_text(sample.assigned_value)}"
                f" sd {decimal_text(sample.assigned_sd)}"
                if sample.assigned_value is not None and sample.assigned_sd is not None
                else "unassigned")
    return (f"{sample.sample_id}\t{sample.distribution_id}\t{sample.analyte}"
            f"\t{assigned} {sample.unit}")


def _summary_payload(summary: DistributionSummary) -> dict[str, object]:
    payload = render_values(summary)
    payload["distribution"] = _distribution_payload(summary.distribution)
    payload["participants"] = list(summary.participants)
    payload["worst_classification"] = (summary.worst_classification.value
                                       if summary.worst_classification else None)
    return payload


def _summary_line(summary: DistributionSummary) -> str:
    worst = summary.worst_classification.value if summary.worst_classification else "unscored"
    return (f"{summary.distribution.distribution_id}\t{summary.distribution.status.value}"
            f"\tsamples {summary.assigned_count}/{summary.sample_count} assigned"
            f"\tresults {summary.scored_count}/{summary.result_count} scored"
            f"\tsatisfactory {summary.satisfactory} questionable {summary.questionable}"
            f"\tunsatisfactory {summary.unsatisfactory}\tworst {worst}"
            f"\tunlinked poor {summary.unlinked_poor}")


def register(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("eqa", help="external quality assessment / proficiency testing")
    commands = parser.add_subparsers(dest="eqa_command", required=True)
    scheme_add = commands.add_parser("scheme-add", help="enrol in an EQA scheme")
    scheme_add.add_argument("--id", required=True, help="unique scheme identifier")
    scheme_add.add_argument("--name", required=True)
    scheme_add.add_argument("--provider", required=True, help="external provider name")
    scheme_add.add_argument("--discipline", required=True,
                            help="blood_grouping, infectious_screening, haematology,"
                                 " coagulation, or component_quality")
    scheme_add.add_argument("--distributions-per-year", type=int, required=True)
    scheme_add.add_argument("--enrolled-on", default=None, help="enrolment date, YYYY-MM-DD")
    cli.add_notes_argument(scheme_add)
    schemes = commands.add_parser("schemes", help="list EQA schemes")
    schemes.add_argument("--discipline", default=None)
    cli.add_page_arguments(schemes)
    _register_distributions(commands)
    _register_samples(commands)


def _register_distributions(commands: cli.SubParsers) -> None:
    add = commands.add_parser("distribution-add", help="plan one distribution round")
    add.add_argument("--id", required=True, help="unique distribution identifier")
    add.add_argument("--scheme", required=True, help="scheme identifier")
    add.add_argument("--reference", required=True, help="provider round reference")
    add.add_argument("--issued-on", required=True, help="issue date, YYYY-MM-DD")
    add.add_argument("--closes-on", required=True, help="closing date, YYYY-MM-DD")
    cli.add_notes_argument(add)
    listing = commands.add_parser("distributions", help="list distributions")
    listing.add_argument("--scheme", default=None)
    listing.add_argument("--status", default=None)
    listing.add_argument("--on", default=None, help="as-of date for overdue, YYYY-MM-DD")
    cli.add_page_arguments(listing)
    show = commands.add_parser("distribution-show", help="one distribution and its scores")
    show.add_argument("distribution_id")
    for verb, help_text in (("distribution-open", "open a planned distribution"),
                            ("distribution-submit", "submit results to the provider"),
                            ("distribution-evaluate", "evaluate assigned values; exit 1 if poor"),
                            ("distribution-close", "close once poor results are linked"),
                            ("distribution-cancel", "cancel before submission")):
        move = commands.add_parser(verb, help=help_text)
        move.add_argument("distribution_id")
        cli.add_at_argument(move)


def _register_samples(commands: cli.SubParsers) -> None:
    add = commands.add_parser("sample-add", help="add a blind sample to a distribution")
    add.add_argument("--id", required=True, help="unique sample identifier")
    add.add_argument("--distribution", required=True)
    add.add_argument("--analyte", required=True, help="analyte identifier, e.g. haemoglobin")
    add.add_argument("--unit", required=True, help="reporting unit, e.g. g/L")
    cli.add_notes_argument(add)
    listing = commands.add_parser("samples", help="list a distribution's samples")
    listing.add_argument("distribution_id")
    cli.add_page_arguments(listing)
    assign = commands.add_parser("sample-assign",
                                 help="record assigned value/SD; exit 1 if results score poor")
    assign.add_argument("sample_id")
    assign.add_argument("--assigned-value", required=True, help="exact decimal")
    assign.add_argument("--assigned-sd", required=True, help="exact decimal, positive")
    cli.add_at_argument(assign)


def _scheme_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    enrolled = parse_date_or_none(args.enrolled_on, "enrolled-on") or utc_now().date()
    scheme = eqa.EqaScheme(args.id, args.name, args.provider,
                           eqa.EqaDiscipline.parse(args.discipline),
                           args.distributions_per_year, enrolled, notes=args.notes)
    stored = EqaStore(store).add_scheme(scheme, actor=args.actor)
    cli.emit_record(args, "scheme", stored, _scheme_line(stored), out)
    return 0


def _schemes(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    discipline = cli.parse_or_none(eqa.EqaDiscipline, args.discipline)
    schemes = EqaStore(store).list_schemes(discipline=discipline, **cli.page_kwargs(args))
    cli.emit_records(args, "schemes", schemes, _scheme_line, "no EQA schemes found", out=out)
    return 0


def _distribution_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    distribution = eqa.EqaDistribution(
        args.id, args.scheme, args.reference, parse_date(args.issued_on, "issued-on"),
        parse_date(args.closes_on, "closes-on"), notes=args.notes)
    stored = EqaStore(store).add_distribution(distribution, actor=args.actor)
    cli.emit(args, {"distribution": _distribution_payload(stored)},
             _distribution_line(stored, stored.issued_on), out)
    return 0


def _distributions(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = cli.on_date(args)
    distributions = EqaStore(store).list_distributions(
        scheme_id=args.scheme, status=cli.parse_or_none(eqa.DistributionStatus, args.status),
        **cli.page_kwargs(args))
    cli.emit_listing(args, "distributions",
                     [_distribution_payload(entry, on) for entry in distributions],
                     [_distribution_line(entry, on) for entry in distributions],
                     "no distributions found", out=out)
    return 0


def _distribution_show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = EqaStore(store).distribution_summary(args.distribution_id)
    cli.emit(args, {"summary": _summary_payload(summary)}, _summary_line(summary), out)
    worst = summary.worst_classification
    return 1 if worst is not None and worst.is_poor else 0


_TRANSITION_TARGETS = {
    "distribution-open": eqa.DistributionStatus.OPEN,
    "distribution-submit": eqa.DistributionStatus.SUBMITTED,
    "distribution-evaluate": eqa.DistributionStatus.EVALUATED,
    "distribution-close": eqa.DistributionStatus.CLOSED,
    "distribution-cancel": eqa.DistributionStatus.CANCELLED,
}


def _distribution_move(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    eqa_store = EqaStore(store)
    moved = eqa_store.transition_distribution(
        args.distribution_id, _TRANSITION_TARGETS[args.eqa_command],
        actor=args.actor, at=cli.at_moment(args))
    summary = eqa_store.distribution_summary(moved.distribution_id)
    cli.emit(args, {"summary": _summary_payload(summary)}, _summary_line(summary), out)
    if args.eqa_command == "distribution-evaluate":
        worst = summary.worst_classification
        return 1 if worst is not None and worst.is_poor else 0
    return 0


def _sample_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    sample = eqa.EqaSample(args.id, args.distribution, args.analyte, args.unit,
                           notes=args.notes)
    stored = EqaStore(store).add_sample(sample, actor=args.actor)
    cli.emit(args, {"sample": _sample_payload(stored)}, _sample_line(stored), out)
    return 0


def _samples(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    samples = EqaStore(store).list_samples(args.distribution_id, **cli.page_kwargs(args))
    cli.emit_scoped_listing(args, "samples", [_sample_payload(s) for s in samples],
                            [_sample_line(s) for s in samples], "no samples found",
                            out=out, distribution_id=args.distribution_id)
    return 0


def _sample_assign(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    eqa_store = EqaStore(store)
    stored = eqa_store.assign_sample(
        args.sample_id, parse_qc_decimal(args.assigned_value, "assigned_value"),
        parse_qc_decimal(args.assigned_sd, "assigned_sd"),
        actor=args.actor, at=cli.at_moment(args))
    cli.emit(args, {"sample": _sample_payload(stored)}, _sample_line(stored), out)
    return 0


AREA = cli.DbArea("eqa", register, cli.area_run(
    {"scheme-add": _scheme_add, "schemes": _schemes,
     "distribution-add": _distribution_add, "distributions": _distributions,
     "distribution-show": _distribution_show,
     **dict.fromkeys(_TRANSITION_TARGETS, _distribution_move),
     "sample-add": _sample_add, "samples": _samples, "sample-assign": _sample_assign},
    "eqa_command"))
