"""Accreditation commands: standards, evidence, assessment, readiness.

``readiness``, ``score``, ``overdue`` and ``summary`` print their
full payload and exit 1 when the answer is noncompliant or carries
overdue actions; unusable input exits 2 and a refused lifecycle
move exits 1, as elsewhere.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import accreditation as ac
from veinline.accreditation_store import AccreditationStore
from veinline.cli import common
from veinline.quality import CapaStatus
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_date_or_none


def register(sub: common.SubParsers) -> None:
    area = sub.add_parser("accreditation",
                          help="standards catalogue, evidence, assessment, readiness")
    commands = area.add_subparsers(dest="accreditation_command", required=True)
    standard_add = commands.add_parser("standard-add", help="catalogue one standard")
    standard_add.add_argument("--id", required=True)
    standard_add.add_argument("--title", required=True)
    standard_add.add_argument("--body", required=True, help="accrediting body")
    standard_add.add_argument("--version", required=True)
    standard_add.add_argument("--effective", required=True, help="YYYY-MM-DD")
    standard_add.add_argument("--review-due", required=True, help="YYYY-MM-DD")
    standards = commands.add_parser("standards", help="list catalogued standards")
    common.add_page_arguments(standards)
    clause_add = commands.add_parser("clause-add", help="add one clause to a standard")
    clause_add.add_argument("--id", required=True)
    clause_add.add_argument("--standard", required=True)
    clause_add.add_argument("--ref", required=True, help="clause reference, e.g. 4.2.1")
    clause_add.add_argument("--group", required=True, help="clause group scored together")
    clause_add.add_argument("--title", required=True)
    clause_add.add_argument("--level", default="mandatory",
                            help="mandatory, recommended or advisory")
    clause_add.add_argument("--requirement", required=True)
    clauses = commands.add_parser("clauses", help="list a standard's clauses")
    clauses.add_argument("standard_id")
    clauses.add_argument("--group", default=None)
    evidence_add = commands.add_parser("evidence-add", help="record evidence for a clause")
    evidence_add.add_argument("--id", required=True)
    evidence_add.add_argument("--clause", required=True)
    evidence_add.add_argument("--kind", default="document",
                              help="document, record, observation, interview, measurement")
    evidence_add.add_argument("--title", required=True)
    evidence_add.add_argument("--reference", required=True,
                              help="controlled reference of the evidence itself")
    evidence_add.add_argument("--collected-on", required=True, help="YYYY-MM-DD")
    evidence_add.add_argument("--collected-by", default="", help="default: the actor")
    evidence_add.add_argument("--expires-on", default=None, help="YYYY-MM-DD")
    common.add_notes_argument(evidence_add)
    evidence = commands.add_parser("evidence", help="list evidence, optionally per clause")
    evidence.add_argument("--clause", default=None)
    common.add_page_arguments(evidence)
    _register_assessment(commands)


def _register_assessment(commands: common.SubParsers) -> None:
    assessment_add = commands.add_parser("assessment-add", help="plan an assessment cycle")
    assessment_add.add_argument("--id", required=True)
    assessment_add.add_argument("--standard", required=True)
    assessment_add.add_argument("--assessor", default="", help="default: the actor")
    assessment_add.add_argument("--scheduled-on", required=True, help="YYYY-MM-DD")
    assessments = commands.add_parser("assessments", help="list assessment cycles")
    assessments.add_argument("--standard", default=None)
    assessments.add_argument("--status", default=None)
    common.add_page_arguments(assessments)
    start = commands.add_parser("assessment-start", help="open a planned cycle")
    start.add_argument("assessment_id")
    common.add_at_argument(start)
    assess = commands.add_parser("assess", help="judge one clause in a running cycle")
    assess.add_argument("assessment_id")
    assess.add_argument("--id", required=True, help="finding identifier")
    assess.add_argument("--clause", required=True)
    assess.add_argument("--outcome", required=True,
                        help="conforming, observation, minor or major")
    assess.add_argument("--raised-on", required=True, help="YYYY-MM-DD")
    assess.add_argument("--description", default="",
                        help="required unless the clause conforms")
    assess.add_argument("--evidence", default=None, help="evidence item judged")
    findings = commands.add_parser("findings", help="list a cycle's findings")
    findings.add_argument("assessment_id")
    score = commands.add_parser("score", help="exact compliance score by clause group")
    score.add_argument("assessment_id")
    action_add = commands.add_parser("action-add",
                                     help="answer a finding; due date follows severity")
    action_add.add_argument("--id", required=True)
    action_add.add_argument("--finding", required=True)
    action_add.add_argument("--description", required=True)
    action_add.add_argument("--owner", required=True)
    actions = commands.add_parser("actions", help="list corrective actions")
    actions.add_argument("--finding", default=None)
    common.add_page_arguments(actions)
    progress = commands.add_parser("action-progress", help="move an action's status")
    progress.add_argument("action_id")
    progress.add_argument("--status", required=True,
                          help="in_progress, done or verified")
    common.add_at_argument(progress)
    overdue = commands.add_parser("overdue", help="corrective actions past their deadline")
    overdue.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    close = commands.add_parser("assessment-close", help="close a fully judged cycle")
    close.add_argument("assessment_id")
    close.add_argument("--conclusion", required=True)
    common.add_at_argument(close)
    readiness = commands.add_parser("readiness",
                                    help="would this standard survive an assessor?")
    readiness.add_argument("standard_id")
    readiness.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    summary = commands.add_parser("summary", help="service-wide accreditation position")
    summary.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")


def _standard_line(standard: ac.Standard) -> str:
    return (f"{standard.standard_id}\t{standard.body}\t{standard.version}"
            f"\t{standard.effective_on}..{standard.review_due_on}\t{standard.title}")


def _clause_line(clause: ac.Clause) -> str:
    return (f"{clause.clause_id}\t{clause.standard_id}\t{clause.clause_ref}"
            f"\t{clause.clause_group}\t{clause.requirement_level.value}\t{clause.title}")


def _evidence_line(evidence: ac.Evidence) -> str:
    expiry = f"\texpires {evidence.expires_on}" if evidence.expires_on else ""
    return (f"{evidence.evidence_id}\t{evidence.clause_id}\t{evidence.kind.value}"
            f"\t{evidence.reference}\tcollected {evidence.collected_on}{expiry}"
            f"\t{evidence.title}")


def _standard_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    standard = ac.Standard(args.id, args.title, args.body, args.version,
                           parse_date(args.effective, "effective"),
                           parse_date(args.review_due, "review-due"))
    added = AccreditationStore(store).add_standard(standard, actor=args.actor)
    common.log.info("accreditation.standard_added", standard_id=added.standard_id,
                    actor=args.actor)
    common.emit_record(args, "standard", added, _standard_line(added), out)
    return 0


def _standards(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AccreditationStore(store).list_standards(**common.page_kwargs(args))
    common.emit_records(args, "standards", listed, _standard_line,
                        "no standards catalogued", out=out)
    return 0


def _clause_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    clause = ac.Clause(args.id, args.standard, args.ref, args.group, args.title,
                       ac.RequirementLevel.parse(args.level), args.requirement)
    added = AccreditationStore(store).add_clause(clause, actor=args.actor)
    common.emit_record(args, "clause", added, _clause_line(added), out)
    return 0


def _clauses(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AccreditationStore(store).clauses_for(args.standard_id,
                                                   clause_group=args.group)
    common.emit_records(args, "clauses", listed, _clause_line,
                        "no clauses catalogued", out=out)
    return 0


def _evidence_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    evidence = ac.Evidence(
        args.id, args.clause, ac.EvidenceKind.parse(args.kind), args.title,
        args.reference, parse_date(args.collected_on, "collected-on"),
        args.collected_by or args.actor,
        expires_on=parse_date_or_none(args.expires_on, "expires-on"), notes=args.notes)
    added = AccreditationStore(store).add_evidence(evidence, actor=args.actor)
    common.emit_record(args, "evidence", added, _evidence_line(added), out)
    return 0


def _evidence(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AccreditationStore(store).list_evidence(clause_id=args.clause,
                                                     **common.page_kwargs(args))
    common.emit_records(args, "evidence", listed, _evidence_line,
                        "no evidence recorded", out=out)
    return 0


def _assessment_line(cycle: ac.Assessment) -> str:
    return (f"{cycle.assessment_id}\t{cycle.standard_id}\t{cycle.status.value}"
            f"\t{cycle.scheduled_on}\t{cycle.assessor}")


def _finding_line(finding: ac.Finding) -> str:
    due = f"\tdue {finding.due_on}" if finding.due_on else ""
    return (f"{finding.finding_id}\t{finding.assessment_id}\t{finding.clause_id}"
            f"\t{finding.outcome.value}\t{finding.raised_on}{due}\t{finding.description}")


def _action_line(action: ac.CorrectiveAction) -> str:
    return (f"{action.action_id}\t{action.finding_id}\t{action.status.value}"
            f"\tdue {action.due_date}\t{action.owner}\t{action.description}")


def _score_payload(score: ac.ComplianceScore) -> dict[str, object]:
    return {
        "standard_id": score.standard_id, "assessment_id": score.assessment_id,
        "assessed": score.assessed,
        "overall": common.fraction_payload(score.overall, decimal=True),
        "major": score.major, "minor": score.minor, "observations": score.observations,
        "weakest_group": score.weakest_group,
        "groups": [{"clause_group": group.clause_group, "assessed": group.assessed,
                    "conforming": group.conforming, "observations": group.observations,
                    "minor": group.minor, "major": group.major,
                    "score": common.fraction_payload(group.score, decimal=True)}
                   for group in score.groups]}


def _score_lines(score: ac.ComplianceScore) -> list[str]:
    overall = str(score.overall) if score.overall is not None else "unassessed"
    lines = [f"{score.assessment_id}\t{score.standard_id}\toverall {overall}"
             f"\t{score.major} major\t{score.minor} minor"
             f"\t{score.observations} observations"]
    lines += [f"{group.clause_group}\t{group.score}\t{group.assessed} assessed"
              f"\t{group.major} major\t{group.minor} minor" for group in score.groups]
    return lines


def _assessment_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    cycle = ac.Assessment(args.id, args.standard, args.assessor or args.actor,
                          parse_date(args.scheduled_on, "scheduled-on"))
    added = AccreditationStore(store).add_assessment(cycle, actor=args.actor)
    common.emit_record(args, "assessment", added, _assessment_line(added), out)
    return 0


def _assessments(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AccreditationStore(store).list_assessments(
        standard_id=args.standard,
        status=common.parse_or_none(ac.AssessmentStatus, args.status),
        **common.page_kwargs(args))
    common.emit_records(args, "assessments", listed, _assessment_line,
                        "no assessment cycles planned", out=out)
    return 0


def _assessment_start(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    started = AccreditationStore(store).start_assessment(
        args.assessment_id, actor=args.actor, at=common.at_moment(args))
    common.emit_record(args, "assessment", started, _assessment_line(started), out)
    return 0


def _assess(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    finding = ac.Finding(args.id, args.assessment_id, args.clause,
                         ac.FindingOutcome.parse(args.outcome),
                         parse_date(args.raised_on, "raised-on"),
                         description=args.description, evidence_id=args.evidence)
    added = AccreditationStore(store).record_finding(finding, actor=args.actor)
    payload: dict[str, object] = {"finding": render_values(added),
                                  "due_on": common.iso_or_none(added.due_on)}
    common.emit(args, payload, _finding_line(added), out)
    return 0


def _findings(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AccreditationStore(store).findings_for(args.assessment_id)
    common.emit_records(args, "findings", listed, _finding_line,
                        "no findings recorded", out=out)
    return 0


def _score(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    score = AccreditationStore(store).score_for(args.assessment_id)
    common.emit(args, {"score": _score_payload(score)}, "\n".join(_score_lines(score)), out)
    return 1 if score.major else 0


def _action_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    added = AccreditationStore(store).add_action(
        args.id, args.finding, args.description, args.owner, actor=args.actor)
    common.emit_record(args, "action", added, _action_line(added), out)
    return 0


def _actions(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AccreditationStore(store).list_actions(finding_id=args.finding,
                                                    **common.page_kwargs(args))
    common.emit_records(args, "actions", listed, _action_line,
                        "no corrective actions recorded", out=out)
    return 0


def _action_progress(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    moved = AccreditationStore(store).progress_action(
        args.action_id, CapaStatus.parse(args.status), actor=args.actor,
        at=common.at_moment(args))
    common.emit_record(args, "action", moved, _action_line(moved), out)
    return 0


def _overdue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    as_of = common.on_date(args)
    listed = AccreditationStore(store).overdue_actions(as_of)
    entries = [{**render_values(action), "days_overdue": action.days_overdue_on(as_of)}
               for action in listed]
    lines = [f"{_action_line(action)}\t{action.days_overdue_on(as_of)} days overdue"
             for action in listed]
    common.emit(args, {"as_of": as_of.isoformat(), "overdue_actions": entries,
                       "count": len(entries)},
                "\n".join(lines) or f"no corrective actions overdue on {as_of}", out)
    return 1 if listed else 0


def _assessment_close(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = AccreditationStore(store)
    closed = area.close_assessment(args.assessment_id, actor=args.actor,
                                   at=common.at_moment(args), conclusion=args.conclusion)
    score = area.score_for(args.assessment_id)
    payload: dict[str, object] = {"assessment": render_values(closed),
                                  "score": _score_payload(score)}
    common.emit(args, payload,
                _assessment_line(closed) + f"\toverall {score.overall}", out)
    return 1 if score.major else 0


def _readiness_payload(report: ac.Readiness) -> dict[str, object]:
    return {
        "standard_id": report.standard_id, "as_of": report.as_of.isoformat(),
        "ready": report.ready, "blockers": list(report.blockers),
        "clauses": report.clauses, "mandatory_clauses": report.mandatory_clauses,
        "clauses_with_current_evidence": report.clauses_with_current_evidence,
        "mandatory_with_current_evidence": report.mandatory_with_current_evidence,
        "evidence_coverage": common.fraction_payload(report.evidence_coverage,
                                                      decimal=True),
        "mandatory_coverage": common.fraction_payload(report.mandatory_coverage,
                                                       decimal=True),
        "missing_evidence": list(report.missing_evidence),
        "expired_evidence": list(report.expired_evidence),
        "overdue_actions": list(report.overdue_actions),
        "score": _score_payload(report.score)}


def _readiness(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    report = AccreditationStore(store).readiness_for(args.standard_id,
                                                     as_of=common.on_date(args))
    verdict = "ready" if report.ready else "not ready: " + ", ".join(report.blockers)
    lines = [f"{report.standard_id}\t{report.as_of}\t{verdict}",
             f"evidence {report.clauses_with_current_evidence}/{report.clauses} clauses"
             f"\tmandatory {report.mandatory_with_current_evidence}"
             f"/{report.mandatory_clauses}\toverall {report.score.overall}"]
    common.emit(args, {"readiness": _readiness_payload(report)}, "\n".join(lines), out)
    return 0 if report.ready else 1


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = AccreditationStore(store).summary(as_of=common.on_date(args))
    text = (f"{summary.as_of}\t{summary.ready_standards}/{summary.standards} standards ready"
            f"\t{summary.clauses_with_current_evidence}/{summary.clauses} clauses evidenced"
            f"\t{summary.open_major_findings} open major findings"
            f"\t{summary.overdue_actions} overdue actions")
    common.emit(args, {"summary": render_values(summary)}, text, out)
    ready = summary.ready_standards == summary.standards and not summary.overdue_actions
    return 0 if ready else 1


AREA = common.DbArea(
    name="accreditation", register=register,
    run=common.area_run({
        "standard-add": _standard_add, "standards": _standards,
        "clause-add": _clause_add, "clauses": _clauses,
        "evidence-add": _evidence_add, "evidence": _evidence,
        "assessment-add": _assessment_add, "assessments": _assessments,
        "assessment-start": _assessment_start, "assess": _assess,
        "findings": _findings, "score": _score,
        "action-add": _action_add, "actions": _actions,
        "action-progress": _action_progress, "overdue": _overdue,
        "assessment-close": _assessment_close, "readiness": _readiness,
        "summary": _summary,
    }, "accreditation_command"))
