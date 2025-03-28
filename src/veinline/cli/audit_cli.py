"""Clinical audit commands: topics, cycles, cases, analysis, re-audit.

``analyse``/``compare`` print in full and exit 1 below target;
unusable input exits 2, a refused lifecycle move exits 1.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.audit_cycle_store import AuditCycleStore
from veinline.audit_cycles import (
    AuditActionPlan,
    AuditCase,
    AuditCycle,
    AuditFinding,
    AuditTopic,
    AuditTopicKind,
    CriterionOutcome,
    CycleComparison,
    CycleCompliance,
    CycleStatus,
    SampleSource,
)
from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_datetime_argument,
    add_notes_argument,
    add_page_arguments,
    area_run,
    at_moment,
    emit,
    emit_record,
    emit_records,
    fraction_payload,
    log,
    moment_or_now,
    page_kwargs,
    parse_or_none,
)
from veinline.failures import reject
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date


def _topic_line(topic: AuditTopic) -> str:
    return (f"{topic.topic_id}\t{topic.kind.value}\ttarget {topic.target_percent}%"
            f"\t{', '.join(topic.criteria)}\t{topic.title}")


def _cycle_line(cycle: AuditCycle) -> str:
    return (f"{cycle.cycle_id}\t{cycle.topic_id}\t{cycle.status.value}"
            f"\t{cycle.period_start}..{cycle.period_end}"
            f"\tsample {cycle.target_sample_size} ({cycle.sample_source.value})"
            f"\t{cycle.lead_auditor}")


def _compliance_payload(result: CycleCompliance) -> dict[str, object]:
    return {
        "cycle_id": result.cycle_id, "topic_id": result.topic_id, "cases": result.cases,
        "target": fraction_payload(result.target, decimal=True),
        "overall": fraction_payload(result.overall, decimal=True),
        "below_target": result.below_target, "weak_criteria": list(result.weak_criteria),
        "criteria": [{"criterion": item.criterion, "met": item.met, "not_met": item.not_met,
                      "not_applicable": item.not_applicable, "applicable": item.applicable,
                      "compliance": fraction_payload(item.fraction, decimal=True),
                      "meets_target": item.meets_target} for item in result.criteria]}


def _compliance_lines(result: CycleCompliance) -> list[str]:
    overall = str(result.overall) if result.overall is not None else "no applicable findings"
    verdict = "below target" if result.below_target else "meets target"
    lines = [f"{result.cycle_id}\t{result.cases} cases\toverall {overall}"
             f"\ttarget {result.target}\t{verdict}"]
    lines += [f"{item.criterion}\t{item.met}/{item.applicable} met"
              f"\t{item.not_applicable} n/a\t{item.fraction}" for item in result.criteria]
    return lines


def register(sub: SubParsers) -> None:
    audit = sub.add_parser("audit", help="clinical audit topics, cycles and re-audit")
    commands = audit.add_subparsers(dest="audit_command", required=True)
    topic_add = commands.add_parser("topic-add", help="define an audit topic and its criteria")
    topic_add.add_argument("--id", required=True)
    topic_add.add_argument("--kind", required=True, help="consent, wastage, other, ...")
    topic_add.add_argument("--title", required=True)
    topic_add.add_argument("--standard", required=True, help="standard judged against")
    topic_add.add_argument("--target-percent", type=int, required=True)
    topic_add.add_argument("--criterion", action="append", required=True,
                           help="criterion identifier; repeat per criterion")
    topics = commands.add_parser("topics", help="list audit topics")
    topics.add_argument("--kind", default=None)
    add_page_arguments(topics)
    cycle_add = commands.add_parser("cycle-add", help="plan one audit cycle")
    cycle_add.add_argument("--id", required=True)
    cycle_add.add_argument("--topic", required=True)
    cycle_add.add_argument("--period-start", required=True, help="YYYY-MM-DD")
    cycle_add.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    cycle_add.add_argument("--sample-criteria", required=True)
    cycle_add.add_argument("--sample-source", default="transfusion_records")
    cycle_add.add_argument("--target-sample-size", type=int, required=True)
    cycle_add.add_argument("--lead", required=True, help="lead auditor")
    cycle_add.add_argument("--hospital", default=None)
    cycle_add.add_argument("--previous", default=None, help="cycle this re-audits")
    cycles = commands.add_parser("cycles", help="list audit cycles")
    cycles.add_argument("--topic", default=None)
    cycles.add_argument("--status", default=None)
    add_page_arguments(cycles)
    _register_case_and_analysis(commands)


def _register_case_and_analysis(commands: SubParsers) -> None:
    case_add = commands.add_parser("case-add", help="record one sampled case and its findings")
    case_add.add_argument("cycle_id")
    case_add.add_argument("--id", required=True, help="unique case identifier")
    case_add.add_argument("--case-ref", required=True, help="opaque case reference")
    case_add.add_argument("--finding", action="append", required=True,
                          help="criterion=met|not_met|not_applicable, repeated")
    case_add.add_argument("--source-record", default=None)
    case_add.add_argument("--assessed-by", default="", help="assessor (default: the actor)")
    add_datetime_argument(case_add, "--assessed-at")
    add_notes_argument(case_add)
    sample = commands.add_parser("sample", help="next unsampled records for a cycle")
    sample.add_argument("cycle_id")
    sample.add_argument("--limit", type=int, default=100)
    analyse = commands.add_parser("analyse", help="close collection and report compliance")
    analyse.add_argument("cycle_id")
    add_at_argument(analyse)
    action_add = commands.add_parser("action-add", help="plan action after analysis")
    action_add.add_argument("cycle_id")
    action_add.add_argument("--id", required=True)
    action_add.add_argument("--description", required=True)
    action_add.add_argument("--owner", required=True)
    action_add.add_argument("--due", required=True, help="due date, YYYY-MM-DD")
    action_add.add_argument("--criterion", default=None)
    action_add.add_argument("--capa", default=None, help="quality CAPA carrying this action")
    action_add.add_argument("--nonconformance", default=None)
    compare = commands.add_parser("compare", help="re-audit comparison vs the previous cycle")
    compare.add_argument("cycle_id")
    compare.add_argument("--previous", default=None)
    close = commands.add_parser("close", help="close an analysed cycle with its conclusion")
    close.add_argument("cycle_id")
    close.add_argument("--conclusion", required=True)
    add_at_argument(close)


def _topic_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    topic = AuditTopic(args.id, AuditTopicKind.parse(args.kind), args.title, args.standard,
                       args.target_percent, tuple(args.criterion))
    added = AuditCycleStore(store).add_topic(topic, actor=args.actor)
    log.info("audit.topic_added", topic_id=added.topic_id, actor=args.actor)
    emit_record(args, "audit_topic", added, _topic_line(added), out)
    return 0


def _topics(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AuditCycleStore(store).list_topics(
        kind=parse_or_none(AuditTopicKind, args.kind), **page_kwargs(args))
    emit_records(args, "audit_topics", listed, _topic_line, "no audit topics found", out=out)
    return 0


def _cycle_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    cycle = AuditCycle(
        args.id, args.topic, parse_date(args.period_start, "period-start"),
        parse_date(args.period_end, "period-end"), args.sample_criteria,
        SampleSource.parse(args.sample_source), args.target_sample_size, args.lead,
        hospital_id=args.hospital, previous_cycle_id=args.previous)
    added = AuditCycleStore(store).add_cycle(cycle, actor=args.actor)
    emit_record(args, "audit_cycle", added, _cycle_line(added), out)
    return 0


def _cycles(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AuditCycleStore(store).list_cycles(
        topic_id=args.topic, status=parse_or_none(CycleStatus, args.status),
        **page_kwargs(args))
    emit_records(args, "audit_cycles", listed, _cycle_line, "no audit cycles found", out=out)
    return 0


def _parse_finding(case_id: str, text: str) -> AuditFinding:
    criterion, separator, outcome = text.partition("=")
    if not separator or not criterion.strip() or not outcome.strip():
        reject(f"finding {text!r} is not criterion=outcome", "bad_finding")
    return AuditFinding(case_id, criterion.strip(), CriterionOutcome.parse(outcome))


def _case_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    case = AuditCase(args.id, args.cycle_id, args.case_ref, args.assessed_by or args.actor,
                     moment_or_now(args.assessed_at, "assessed-at"),
                     source_record_id=args.source_record, notes=args.notes)
    findings = tuple(_parse_finding(args.id, text) for text in args.finding)
    added = AuditCycleStore(store).add_case(case, findings, actor=args.actor)
    payload: dict[str, object] = {"audit_case": render_values(added),
               "findings": [render_values(item) for item in findings]}
    emit(args, payload, f"{added.case_id}\t{added.cycle_id}\t{added.case_ref}", out)
    return 0


def _sample(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    candidates = AuditCycleStore(store).sample_candidates(args.cycle_id, limit=args.limit)
    payload: dict[str, object] = {
        "cycle_id": args.cycle_id, "count": len(candidates),
        "candidates": [render_values(item) for item in candidates]}
    lines = [f"{item.source_record_id}\t{item.case_ref}\t{item.occurred_on}"
             for item in candidates]
    emit(args, payload, "\n".join(lines) or "no unsampled records in the cycle period", out)
    return 0


def _analyse(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = AuditCycleStore(store).analyse_cycle(
        args.cycle_id, actor=args.actor, at=at_moment(args))
    emit(args, {"compliance": _compliance_payload(result)},
         "\n".join(_compliance_lines(result)), out)
    return 1 if result.below_target else 0


def _action_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    plan = AuditActionPlan(args.id, args.cycle_id, args.description, args.owner,
                           parse_date(args.due, "due"), criterion=args.criterion,
                           capa_id=args.capa, nonconformance_id=args.nonconformance)
    added = AuditCycleStore(store).add_action_plan(plan, actor=args.actor)
    emit_record(args, "audit_action_plan", added,
                f"{added.action_id}\t{added.cycle_id}\tdue {added.due_date}\t{added.owner}"
                f"\t{added.description}", out)
    return 0


def _compare(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    compared: CycleComparison = AuditCycleStore(store).compare(
        args.cycle_id, previous_cycle_id=args.previous)
    payload: dict[str, object] = {
        "current": _compliance_payload(compared.current),
        "previous": _compliance_payload(compared.previous),
        "overall_delta": fraction_payload(compared.overall_delta, decimal=True),
        "improved": list(compared.improved), "regressed": list(compared.regressed),
        "criteria": [{"criterion": item.criterion,
                      "current": fraction_payload(item.current, decimal=True),
                      "previous": fraction_payload(item.previous, decimal=True),
                      "delta": fraction_payload(item.delta, decimal=True)}
                     for item in compared.criteria]}
    lines = _compliance_lines(compared.current)
    lines.append(f"previous {compared.previous.cycle_id}\toverall "
                 f"{compared.previous.overall}\tdelta {compared.overall_delta}")
    emit(args, payload, "\n".join(lines), out)
    return 1 if compared.current.below_target else 0


def _close(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    closed = AuditCycleStore(store).close_cycle(
        args.cycle_id, actor=args.actor, at=at_moment(args), conclusion=args.conclusion)
    emit_record(args, "audit_cycle", closed, _cycle_line(closed), out)
    return 0


_HANDLERS = {"topic-add": _topic_add, "topics": _topics, "cycle-add": _cycle_add,
             "cycles": _cycles, "case-add": _case_add, "sample": _sample,
             "analyse": _analyse, "action-add": _action_add, "compare": _compare,
             "close": _close}

AREA = DbArea("audit", register, area_run(_HANDLERS, "audit_command"))
