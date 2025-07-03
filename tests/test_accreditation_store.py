"""Accreditation store: catalogue guards, lifecycle, deadlines, readiness."""

from __future__ import annotations

from datetime import date

from conftest import ACTOR, NOW, refused
from test_accreditation_domain import (
    catalogue,
    evidence_for_all,
    make_clause,
    make_evidence,
    make_standard,
)
from veinline import accreditation as ac
from veinline.accreditation_store import AccreditationStore
from veinline.store import Store

AS_OF = date(2026, 12, 24)
RAISED = date(2026, 12, 1)


def seeded(store: Store) -> AccreditationStore:
    area = AccreditationStore(store)
    area.add_standard(make_standard(), actor=ACTOR)
    for clause in catalogue():
        area.add_clause(clause, actor=ACTOR)
    for evidence in evidence_for_all():
        area.add_evidence(evidence, actor=ACTOR)
    return area


def running_cycle(area: AccreditationStore) -> ac.Assessment:
    area.add_assessment(ac.Assessment("AS-1", "STD-1", "assessor-1", RAISED), actor=ACTOR)
    return area.start_assessment("AS-1", actor=ACTOR, at=NOW)


def judge_all(area: AccreditationStore) -> None:
    outcomes = {"CL-1": ac.FindingOutcome.CONFORMING, "CL-2": ac.FindingOutcome.MINOR,
                "CL-3": ac.FindingOutcome.OBSERVATION, "CL-4": ac.FindingOutcome.MAJOR,
                "CL-5": ac.FindingOutcome.CONFORMING}
    for clause_id, outcome in outcomes.items():
        area.record_finding(ac.Finding(
            f"F-{clause_id}", "AS-1", clause_id, outcome, RAISED,
            description="" if outcome is ac.FindingOutcome.CONFORMING else "gap",
            evidence_id=f"EV-{clause_id}"), actor=ACTOR)


def test_catalogue_round_trip_and_duplicates(store: Store) -> None:
    area = seeded(store)
    assert area.get_standard("STD-1").version == "2026.1"
    assert [item.standard_id for item in area.list_standards()] == ["STD-1"]
    assert [item.clause_ref for item in area.clauses_for("STD-1")] == [
        "6.1", "4.1", "4.2", "5.1", "5.2"]  # ordered by group, then ref
    assert [item.clause_id for item in
            area.clauses_for("STD-1", clause_group="testing")] == ["CL-3", "CL-4"]
    assert len(area.evidence_for_standard("STD-1")) == 5
    assert [item.evidence_id for item in area.list_evidence(clause_id="CL-1")] == ["EV-CL-1"]
    refused("duplicate_standard",
            lambda: area.add_standard(make_standard(), actor=ACTOR))
    refused("duplicate_clause", lambda: area.add_clause(catalogue()[0], actor=ACTOR))
    refused("duplicate_clause_ref", lambda: area.add_clause(
        make_clause("CL-9", "4.1", "other"), actor=ACTOR))
    refused("standard_not_found", lambda: area.add_clause(
        make_clause("CL-9", "9.1", standard_id="STD-9"), actor=ACTOR))
    refused("clause_not_found", lambda: area.add_evidence(
        make_evidence("CL-99", evidence_id="EV-9"), actor=ACTOR))
    refused("duplicate_evidence",
            lambda: area.add_evidence(evidence_for_all()[0], actor=ACTOR))
    refused("standard_not_found", lambda: area.clauses_for("STD-9"))
    refused("clause_not_found", lambda: area.list_evidence(clause_id="CL-99"))
    refused("blank_actor", lambda: area.add_standard(
        make_standard(standard_id="STD-2"), actor=" "))


def test_assessment_must_start_planned_with_clauses(store: Store) -> None:
    area = AccreditationStore(store)
    area.add_standard(make_standard(), actor=ACTOR)
    refused("standard_has_no_clauses", lambda: area.add_assessment(
        ac.Assessment("AS-1", "STD-1", "assessor-1", RAISED), actor=ACTOR))
    area.add_clause(catalogue()[0], actor=ACTOR)
    refused("assessment_must_start_planned", lambda: area.add_assessment(
        ac.Assessment("AS-1", "STD-1", "assessor-1", RAISED,
                      status=ac.AssessmentStatus.IN_PROGRESS), actor=ACTOR))
    cycle = area.add_assessment(
        ac.Assessment("AS-1", "STD-1", "assessor-1", RAISED), actor=ACTOR)
    assert cycle.status is ac.AssessmentStatus.PLANNED
    refused("duplicate_assessment", lambda: area.add_assessment(
        ac.Assessment("AS-1", "STD-1", "assessor-1", RAISED), actor=ACTOR))
    assert [item.assessment_id for item in area.list_assessments(
        standard_id="STD-1", status=ac.AssessmentStatus.PLANNED)] == ["AS-1"]
    refused("standard_not_found", lambda: area.list_assessments(standard_id="STD-9"))
    started = area.start_assessment("AS-1", actor=ACTOR, at=NOW)
    assert started.status is ac.AssessmentStatus.IN_PROGRESS
    refused("invalid_assessment_transition",
            lambda: area.start_assessment("AS-1", actor=ACTOR, at=NOW))


def test_findings_only_while_running_and_once_per_clause(store: Store) -> None:
    area = seeded(store)
    area.add_assessment(ac.Assessment("AS-1", "STD-1", "assessor-1", RAISED), actor=ACTOR)
    finding = ac.Finding("F-1", "AS-1", "CL-1", ac.FindingOutcome.CONFORMING, RAISED)
    refused("assessment_not_in_progress",
            lambda: area.record_finding(finding, actor=ACTOR))
    area.start_assessment("AS-1", actor=ACTOR, at=NOW)
    assert area.record_finding(finding, actor=ACTOR) == finding
    refused("clause_already_judged", lambda: area.record_finding(
        ac.Finding("F-2", "AS-1", "CL-1", ac.FindingOutcome.MINOR, RAISED,
                   description="again"), actor=ACTOR))
    refused("duplicate_finding", lambda: area.record_finding(
        ac.Finding("F-1", "AS-1", "CL-2", ac.FindingOutcome.CONFORMING, RAISED),
        actor=ACTOR))
    refused("evidence_clause_mismatch", lambda: area.record_finding(
        ac.Finding("F-3", "AS-1", "CL-2", ac.FindingOutcome.CONFORMING, RAISED,
                   evidence_id="EV-CL-1"), actor=ACTOR))
    area.add_standard(make_standard(standard_id="STD-2"), actor=ACTOR)
    area.add_clause(make_clause("CL-9", "1.1", standard_id="STD-2"), actor=ACTOR)
    refused("finding_clause_outside_standard", lambda: area.record_finding(
        ac.Finding("F-4", "AS-1", "CL-9", ac.FindingOutcome.CONFORMING, RAISED),
        actor=ACTOR))
    assert [item.finding_id for item in area.findings_for("AS-1")] == ["F-1"]
    refused("assessment_not_found", lambda: area.findings_for("AS-99"))
