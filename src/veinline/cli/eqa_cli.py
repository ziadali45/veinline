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
from veinline.eqa_store import DistributionSummary, EqaStore, ParticipantPerformance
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


def _band_text(band: eqa.PerformanceClass | None) -> str | None:
    return band.value if band is not None else None


def _summary_payload(summary: DistributionSummary) -> dict[str, object]:
    return {**render_values(summary), "scored_count": summary.scored_count,
            "distribution": _distribution_payload(summary.distribution),
            "participants": list(summary.participants),
            "worst_classification": _band_text(summary.worst_classification)}


def _band_line(counts: eqa.BandCounts) -> str:
    return (f"satisfactory {counts.satisfactory} questionable {counts.questionable}"
            f"\tunsatisfactory {counts.unsatisfactory}")


def _summary_line(summary: DistributionSummary) -> str:
    worst = summary.worst_classification.value if summary.worst_classification else "unscored"
    return (f"{summary.distribution.distribution_id}\t{summary.distribution.status.value}"
            f"\tsamples {summary.assigned_count}/{summary.sample_count} assigned"
            f"\tresults {summary.scored_count}/{summary.result_count} scored"
            f"\t{_band_line(summary.counts)}\tworst {worst}"
            f"\tunlinked poor {summary.unlinked_poor}")


def _paged_listing(commands: cli.SubParsers, verb: str,
                   help_text: str) -> argparse.ArgumentParser:
    listing = commands.add_parser(verb, help=help_text)
    cli.add_page_arguments(listing)
    return listing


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
    schemes = _paged_listing(commands, "schemes", "list EQA schemes")
    schemes.add_argument("--discipline", default=None)
    _register_distributions(commands)
    _register_samples(commands)
    _register_results(commands)


def _register_distributions(commands: cli.SubParsers) -> None:
    add = commands.add_parser("distribution-add", help="plan one distribution round")
    add.add_argument("--id", required=True, help="unique distribution identifier")
    add.add_argument("--scheme", required=True, help="scheme identifier")
    add.add_argument("--reference", required=True, help="provider round reference")
    add.add_argument("--issued-on", required=True, help="issue date, YYYY-MM-DD")
    add.add_argument("--closes-on", required=True, help="closing date, YYYY-MM-DD")
    cli.add_notes_argument(add)
    listing = _paged_listing(commands, "distributions", "list distributions")
    listing.add_argument("--scheme", default=None)
    listing.add_argument("--status", default=None)
    listing.add_argument("--on", default=None, help="as-of date for overdue, YYYY-MM-DD")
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
    listing = _paged_listing(commands, "samples", "list a distribution's samples")
    listing.add_argument("distribution_id")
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


def _emit_summary(args: argparse.Namespace, summary: DistributionSummary,
                  out: TextIO) -> int:
    """Emit one distribution summary; exit 1 when its worst band is poor."""
    cli.emit(args, {"summary": _summary_payload(summary)}, _summary_line(summary), out)
    worst = summary.worst_classification
    return 1 if worst is not None and worst.is_poor else 0


def _distribution_show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _emit_summary(args, EqaStore(store).distribution_summary(args.distribution_id),
                         out)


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
    code = _emit_summary(args, eqa_store.distribution_summary(moved.distribution_id), out)
    return code if args.eqa_command == "distribution-evaluate" else 0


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
    scored = [entry for entry in eqa_store.scored_results(
        distribution_id=stored.distribution_id) if entry.sample.sample_id == stored.sample_id]
    payload: dict[str, object] = {"sample": _sample_payload(stored),
                                  "results": [_scored_payload(entry) for entry in scored],
                                  "count": len(scored)}
    lines = [_sample_line(stored), *(_scored_line(entry) for entry in scored)]
    cli.emit(args, payload, "\n".join(lines), out)
    return 1 if any(entry.classification.is_poor for entry in scored) else 0



def _register_results(commands: cli.SubParsers) -> None:
    record = commands.add_parser("result-record",
                                 help="record a participant result; exit 1 if scored poor")
    record.add_argument("--id", required=True, help="unique result identifier")
    record.add_argument("--distribution", required=True)
    record.add_argument("--sample", required=True)
    record.add_argument("--participant", required=True, help="participant/lab identifier")
    record.add_argument("--value", required=True, help="measured value, exact decimal")
    record.add_argument("--method", required=True, help="analyser/method used")
    cli.add_mutation_arguments(record)
    listing = _paged_listing(commands, "results",
                             "list results; exit 1 if any scored poor")
    listing.add_argument("--distribution", default=None)
    listing.add_argument("--participant", default=None)
    listing.add_argument("--analyte", default=None)
    performance = commands.add_parser(
        "performance", help="cumulative performance; exit 1 if poor or unscored")
    performance.add_argument("--participant", required=True)
    performance.add_argument("--analyte", default=None)
    link = commands.add_parser("action-link",
                               help="link a poor result to a nonconformance and/or CAPA")
    link.add_argument("--id", required=True, help="unique link identifier")
    link.add_argument("--result", required=True)
    link.add_argument("--reason", required=True)
    link.add_argument("--nonconformance", default=None)
    link.add_argument("--capa", default=None)
    cli.add_notes_argument(link)
    actions = _paged_listing(commands, "actions", "list corrective-action links")
    actions.add_argument("--result", default=None)


def _result_payload(result: eqa.ParticipantResult, sample: eqa.EqaSample,
                    scored: eqa.ScoredResult | None) -> dict[str, object]:
    return {**render_values(result, value=decimal_text(result.value)),
            "analyte": sample.analyte, "unit": sample.unit,
            "z": cli.fraction_payload(scored.z, decimal=True) if scored else None,
            "classification": _band_text(scored.classification) if scored else None,
            "bias": cli.fraction_payload(scored.bias, decimal=True) if scored else None,
            "bias_percent": (cli.fraction_payload(scored.bias_percent, decimal=True)
                             if scored else None)}


def _scored_payload(scored: eqa.ScoredResult) -> dict[str, object]:
    return _result_payload(scored.result, scored.sample, scored)


def _result_line(result: eqa.ParticipantResult, sample: eqa.EqaSample,
                 scored: eqa.ScoredResult | None) -> str:
    verdict = "unassigned" if scored is None else (
        f"z {cli.fraction_payload(scored.z, decimal=True)['decimal']}"  # type: ignore[index]
        f" {scored.classification.value}")
    return (f"{result.result_id}\t{result.participant_id}\t{sample.analyte}"
            f"\t{decimal_text(result.value)} {sample.unit}\t{verdict}\t{result.method}")


def _scored_line(scored: eqa.ScoredResult) -> str:
    return _result_line(scored.result, scored.sample, scored)


def _result_record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = eqa.ParticipantResult(
        args.id, args.distribution, args.sample, args.participant,
        parse_qc_decimal(args.value, "value"), args.method,
        cli.at_moment(args), args.actor, notes=args.notes)
    outcome = EqaStore(store).record_result(result, actor=args.actor)
    cli.log.info("eqa.result_recorded", result_id=outcome.result.result_id,
                 classification=(outcome.scored.classification.value
                                 if outcome.scored else "unassigned"), actor=args.actor)
    cli.emit(args, {"result": _result_payload(outcome.result, outcome.sample,
                                              outcome.scored)},
             _result_line(outcome.result, outcome.sample, outcome.scored), out)
    return 1 if outcome.scored is not None and outcome.scored.classification.is_poor else 0


def _results(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    eqa_store = EqaStore(store)
    results = eqa_store.list_results(distribution_id=args.distribution,
                                     participant_id=args.participant,
                                     analyte=args.analyte, **cli.page_kwargs(args))
    payloads: list[dict[str, object]] = []
    lines: list[str] = []
    poor = False
    for result in results:
        sample = eqa_store.get_sample(result.sample_id)
        scored = eqa.score_result(result, sample)
        payloads.append(_result_payload(result, sample, scored))
        lines.append(_result_line(result, sample, scored))
        poor = poor or (scored is not None and scored.classification.is_poor)
    cli.emit_listing(args, "results", payloads, lines, "no EQA results found", out=out)
    return 1 if poor else 0


def _performance_payload(summary: eqa.PerformanceSummary) -> dict[str, object]:
    fractions = {name: cli.fraction_payload(getattr(summary, name), decimal=True)
                 for name in ("satisfactory_rate", "mean_z", "mean_abs_z", "max_abs_z")}
    return {**render_values(summary), **fractions, "count": summary.count,
            "poor": summary.poor,
            "persistent_poor": summary.persistent_poor,
            "persistent_reasons": list(summary.persistent_reasons),
            "worst_classification": _band_text(summary.worst_classification)}


def _performance_line(summary: eqa.PerformanceSummary) -> str:
    scope = summary.analyte or "all analytes"
    rate = cli.fraction_payload(summary.satisfactory_rate, decimal=True)
    line = (f"{summary.participant_id}\t{scope}\tn {summary.count}"
            f"\t{_band_line(summary.counts)}"
            f"\trate {rate['decimal'] if rate else '-'}")
    if summary.persistent_poor:
        line += f"\tpersistent poor: {', '.join(summary.persistent_reasons)}"
    return line


def _performance(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    performance: ParticipantPerformance = EqaStore(store).performance(
        args.participant, analyte=args.analyte)
    payload: dict[str, object] = {
        "participant_id": performance.participant_id,
        "overall": _performance_payload(performance.overall),
        "by_analyte": {analyte: _performance_payload(summary)
                       for analyte, summary in performance.by_analyte.items()},
        "persistent_analytes": list(performance.persistent_analytes),
        "unlinked_poor": [_scored_payload(entry) for entry in performance.unlinked_poor],
        "results": [_scored_payload(entry) for entry in performance.scored],
    }
    lines = [_performance_line(performance.overall),
             *(_performance_line(summary) for summary in performance.by_analyte.values())]
    cli.emit(args, payload, "\n".join(lines), out)
    return 1 if performance.overall.poor or performance.overall.count == 0 else 0


def _action_link(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    link = eqa.CorrectiveActionLink(args.id, args.result, args.reason,
                                    nonconformance_id=args.nonconformance,
                                    capa_id=args.capa, notes=args.notes)
    stored = EqaStore(store).link_corrective_action(link, actor=args.actor)
    target = stored.nonconformance_id or stored.capa_id
    cli.emit_record(args, "link", stored,
                    f"{stored.link_id}\t{stored.result_id}\t-> {target}\t{stored.reason}",
                    out)
    return 0


def _actions(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    links = EqaStore(store).list_links(result_id=args.result, **cli.page_kwargs(args))
    cli.emit_records(
        args, "actions", links,
        lambda link: (f"{link.link_id}\t{link.result_id}"
                      f"\t-> {link.nonconformance_id or link.capa_id}\t{link.reason}"),
        "no corrective-action links found", out=out)
    return 0

AREA = cli.DbArea("eqa", register, cli.area_run(
    {"scheme-add": _scheme_add, "schemes": _schemes,
     "distribution-add": _distribution_add, "distributions": _distributions,
     "distribution-show": _distribution_show,
     **dict.fromkeys(_TRANSITION_TARGETS, _distribution_move),
     "sample-add": _sample_add, "samples": _samples, "sample-assign": _sample_assign,
     "result-record": _result_record, "results": _results,
     "performance": _performance, "action-link": _action_link, "actions": _actions},
    "eqa_command"))
