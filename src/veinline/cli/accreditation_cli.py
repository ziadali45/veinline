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
