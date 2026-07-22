"""Screening-algorithm commands: evaluate, pool, summary.

``evaluate`` records one donation's infectious panel and answers the
release decision; ``pool`` records a NAT minipool and its member
resolution; ``summary`` reports exact yield per marker. Exit 0 when
the answer is clear/release, 1 with the full payload when anything is
reactive, held, or discarded, 2 for unusable input. ``evaluate`` and
``pool`` mutate (actor required, audited); ``summary`` only reads.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import screening_algo as algo
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.records import render_values
from veinline.screening_algo import Marker, MarkerResult, Outcome
from veinline.screening_algo_store import RecordedEvaluation, ScreeningAlgoStore
from veinline.store import Store

_fraction = cli.decimal_fraction_payload


def register(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("screening-algo",
                            help="donor infectious screening algorithm")
    commands = parser.add_subparsers(dest="screening_algo_command", required=True)
    evaluate = commands.add_parser(
        "evaluate", help="record a donation panel; exit 1 if held/discarded")
    evaluate.add_argument("donation_id")
    evaluate.add_argument("--id", required=True, help="unique evaluation identifier")
    evaluate.add_argument("--result", action="append", default=[],
                          help="MARKER:INITIAL[:REPEAT1,REPEAT2[:CONFIRMATORY]];"
                               " repeatable, e.g. hbsag:reactive:reactive,nonreactive")
    evaluate.add_argument("--incidence", default=None,
                          help="agent=per-100k-donor-years for hbv,hcv,hiv,syphilis;"
                               " adds exact window-period residual risk")
    cli.add_mutation_arguments(evaluate)
    pool = commands.add_parser(
        "pool", help="record a NAT minipool; exit 1 if any member held/discarded")
    pool.add_argument("--id", required=True, help="unique pool identifier")
    pool.add_argument("--marker", required=True, help="nat_hbv, nat_hcv, or nat_hiv")
    pool.add_argument("--members", required=True,
                      help="comma-separated member donation identifiers")
    pool.add_argument("--result", required=True, help="nonreactive, reactive, invalid")
    pool.add_argument("--individual", default=None,
                      help="DONATION:outcome pairs from individual discriminatory NAT")
    cli.add_mutation_arguments(pool)
    commands.add_parser("summary",
                        help="exact yield per marker; exit 1 if reactive/held")


def _parse_result(spec: str) -> MarkerResult:
    parts = spec.split(":")
    if len(parts) not in (2, 3, 4):
        reject(f"result {spec!r} is not MARKER:INITIAL[:REPEATS[:CONFIRMATORY]]",
               "bad_result_spec")
    marker, initial, *rest = parts
    repeats = (tuple(Outcome.parse(part) for part in rest[0].split(",") if part)
               if rest else ())
    confirmatory = (algo.ConfirmatoryOutcome.parse(rest[1])
                    if len(rest) > 1 and rest[1] else None)
    return MarkerResult(Marker.parse(marker), Outcome.parse(initial),
                        repeats, confirmatory)


def _parse_incidence(spec: str | None) -> dict[str, int] | None:
    if spec is None:
        return None
    incidences: dict[str, int] = {}
    for pair in spec.split(","):
        agent, separator, value = pair.partition("=")
        if not separator or not value.strip().lstrip("-").isdigit():
            reject(f"incidence {pair!r} is not agent=integer", "bad_incidence_spec")
        incidences[agent.strip()] = int(value)
    return incidences


def _marker_payload(result: MarkerResult,
                    judged: algo.MarkerAssessment) -> dict[str, object]:
    spec = result.marker.spec
    payload: dict[str, object] = {
        "marker": result.marker.value, "label": spec.label, "agent": spec.agent,
        "assay": spec.assay.value, "window_days": spec.window_days,
        "initial": result.initial.value,
        "repeats": [repeat.value for repeat in result.repeats],
        "confirmatory": result.confirmatory.value if result.confirmatory else None,
        "state": judged.state.value, "disposition": judged.disposition.value,
        "next_step": judged.next_step, "repeat_reactive": judged.repeat_reactive}
    if judged.disposition is algo.Disposition.DISCARD:
        payload["confirmatory_pathway"] = list(algo.confirmatory_pathway(judged))
    return payload


def _evaluate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    results = tuple(_parse_result(spec) for spec in args.result)
    incidences = _parse_incidence(args.incidence)
    recorded: RecordedEvaluation = ScreeningAlgoStore(store).evaluate(
        args.id, args.donation_id, results, evaluated_at=cli.at_moment(args),
        notes=args.notes, actor=args.actor)
    panel = recorded.panel
    payload: dict[str, object] = {
        "evaluation": render_values(recorded.record),
        "decision": panel.decision.value,
        "markers": [_marker_payload(result, judged) for result, judged
                    in zip(recorded.results, panel.assessments, strict=True)],
        "missing": [marker.value for marker in panel.missing],
        "reasons": list(panel.reasons), "next_steps": list(panel.next_steps)}
    if incidences is not None:
        risks = algo.agent_residual_risks(incidences)
        payload["residual_risk"] = {
            "per_agent": {agent: cli.decimal_fraction_payload(risk)
                          for agent, risk in risks.items()},
            "panel": cli.decimal_fraction_payload(sum(risks.values(), Fraction(0)))}
    lines = [f"{args.donation_id}\tdecision {panel.decision.value}"]
    lines += [f"{judged.marker.value}\t{judged.state.value}"
              f"\t{judged.disposition.value}\t{judged.next_step}"
              for judged in panel.assessments]
    lines += [f"{marker.value}\tmissing\theld\ttest_marker"
              for marker in panel.missing]
    return cli.emit_verdict(args, payload, "\n".join(lines), out,
                            ok=panel.decision is algo.ReleaseDecision.RELEASE)


def _parse_individual(spec: str | None) -> dict[str, Outcome]:
    individual: dict[str, Outcome] = {}
    for pair in (spec or "").split(","):
        if not pair:
            continue
        donation_id, separator, outcome = pair.partition(":")
        if not separator or not donation_id.strip():
            reject(f"individual {pair!r} is not DONATION:outcome",
                   "bad_individual_spec")
        individual[donation_id.strip()] = Outcome.parse(outcome)
    return individual


def _pool(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    members = tuple(part.strip() for part in args.members.split(",") if part.strip())
    recorded = ScreeningAlgoStore(store).record_pool(
        args.id, Marker.parse(args.marker), members, Outcome.parse(args.result),
        _parse_individual(args.individual), recorded_at=cli.at_moment(args),
        notes=args.notes, actor=args.actor)
    resolution = recorded.resolution
    payload: dict[str, object] = {
        "pool": render_values(recorded.record),
        "decision": resolution.decision.value,
        "members": [render_values(member) for member in resolution.members],
        "clear": list(resolution.donations(algo.Disposition.CLEAR)),
        "held": list(resolution.donations(algo.Disposition.HELD)),
        "discard": list(resolution.donations(algo.Disposition.DISCARD)),
        "steps": [render_values(step) for step in recorded.steps]}
    lines = [f"{args.id}\t{args.marker}\t{args.result}"
             f"\tdecision {resolution.decision.value}"]
    lines += [f"{member.donation_id}\t{member.disposition.value}"
              f"\t{member.next_step}" for member in resolution.members]
    return cli.emit_verdict(args, payload, "\n".join(lines), out,
                            ok=resolution.decision is algo.ReleaseDecision.RELEASE)


def _yield_payload(analysis: algo.YieldAnalysis) -> dict[str, object]:
    return {"counts": render_values(analysis.counts),
            "initial_rate": cli.decimal_fraction_payload(analysis.initial_rate),
            "repeat_reactive_rate": cli.decimal_fraction_payload(analysis.repeat_reactive_rate),
            "confirmed_yield": cli.decimal_fraction_payload(analysis.confirmed_yield),
            "positive_predictive_value": cli.decimal_fraction_payload(
                analysis.positive_predictive_value),
            "false_positive_share": cli.decimal_fraction_payload(analysis.false_positive_share)}


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = ScreeningAlgoStore(store).summary()
    flagged = (any(summary.decisions.get(decision, 0)
                   for decision in ("hold", "discard"))
               or any(summary.pool_members.get(name, 0)
                      for name in ("held", "discard")))
    payload: dict[str, object] = {
        "evaluations": summary.evaluations, "decisions": summary.decisions,
        "markers": [{"marker": row.marker.value, "label": row.marker.spec.label,
                     **_yield_payload(row.analysis)} for row in summary.markers],
        "overall": _yield_payload(summary.overall),
        "pools": summary.pools, "pool_outcomes": summary.pool_outcomes,
        "pool_members": summary.pool_members, "flagged": bool(flagged)}
    lines = [f"evaluations {summary.evaluations} decisions {summary.decisions}"]
    for row in summary.markers:
        counts, analysis = row.analysis.counts, row.analysis
        lines.append(
            f"{row.marker.value}\ttested {counts.tested}"
            f"\trepeat_reactive {counts.repeat_reactive}"
            f"\tconfirmed {counts.confirmed_positive}"
            f"\tyield {analysis.confirmed_yield}"
            f"\tppv {analysis.positive_predictive_value}")
    lines.append(f"pools {summary.pools} outcomes {summary.pool_outcomes}"
                 f" members {summary.pool_members}")
    return cli.emit_verdict(args, payload, "\n".join(lines), out, ok=not (flagged))


AREA = cli.DbArea("screening-algo", register, cli.area_run(
    {"evaluate": _evaluate, "pool": _pool, "summary": _summary}, "screening_algo_command"))
