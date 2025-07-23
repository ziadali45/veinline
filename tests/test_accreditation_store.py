"""Accreditation store: catalogue guards, lifecycle, deadlines, readiness."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

import pytest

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
from veinline.quality import CapaStatus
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


@pytest.fixture()
def area(store: Store) -> AccreditationStore:
    return seeded(store)


def answer(area: AccreditationStore, action_id: str, finding_id: str) -> ac.CorrectiveAction:
    return area.add_action(action_id, finding_id, f"answer {finding_id}", "owner",
                           actor=ACTOR)


def running_cycle(area: AccreditationStore) -> ac.Assessment:
    area.add_assessment(ac.Assessment("AS-1", "STD-1", "assessor-1", RAISED), actor=ACTOR)
    return area.start_assessment("AS-1", actor=ACTOR, at=NOW)


@pytest.fixture()
def judged(area: AccreditationStore) -> AccreditationStore:
    running_cycle(area)
    judge_all(area)
    return area


def judge_all(area: AccreditationStore) -> None:
    outcomes = {"CL-1": ac.FindingOutcome.CONFORMING, "CL-2": ac.FindingOutcome.MINOR,
                "CL-3": ac.FindingOutcome.OBSERVATION, "CL-4": ac.FindingOutcome.MAJOR,
                "CL-5": ac.FindingOutcome.CONFORMING}
    for clause_id, outcome in outcomes.items():
        area.record_finding(ac.Finding(
            f"F-{clause_id}", "AS-1", clause_id, outcome, RAISED,
            description="" if outcome is ac.FindingOutcome.CONFORMING else "gap",
            evidence_id=f"EV-{clause_id}"), actor=ACTOR)


def test_catalogue_round_trip_and_duplicates(area: AccreditationStore) -> None:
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


def test_findings_only_while_running_and_once_per_clause(area: AccreditationStore) -> None:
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


def test_actions_derive_deadline_and_progress(judged: AccreditationStore) -> None:
    area = judged
    refused("finding_conforming", lambda: area.add_action(
        "CA-1", "F-CL-1", "nothing owed", "owner", actor=ACTOR))
    minor = answer(area, "CA-2", "F-CL-2")
    major = answer(area, "CA-4", "F-CL-4")
    assert minor.due_date == date(2027, 3, 1)  # minor: raised + 90 days
    assert major.due_date == date(2026, 12, 31)  # major: raised + 30 days
    refused("duplicate_action", lambda: area.add_action(
        "CA-2", "F-CL-3", "again", "owner", actor=ACTOR))
    refused("finding_not_found", lambda: area.add_action(
        "CA-9", "F-99", "x", "owner", actor=ACTOR))
    assert [item.action_id for item in area.list_actions(finding_id="F-CL-2")] == ["CA-2"]
    refused("finding_not_found", lambda: area.list_actions(finding_id="F-99"))
    assert area.overdue_actions(date(2026, 12, 31)) == ()
    assert [item.action_id for item in area.overdue_actions(date(2027, 1, 1))] == ["CA-4"]
    moved = area.progress_action("CA-4", CapaStatus.IN_PROGRESS, actor=ACTOR, at=NOW)
    assert moved.status is CapaStatus.IN_PROGRESS
    refused("invalid_accreditation_action_transition", lambda: area.progress_action(
        "CA-4", CapaStatus.VERIFIED, actor=ACTOR, at=NOW))
    area.progress_action("CA-4", CapaStatus.DONE, actor=ACTOR, at=NOW)
    assert area.overdue_actions(date(2027, 1, 1)) == ()  # done meets the deadline


def test_close_requires_every_clause_judged_and_answered(area: AccreditationStore) -> None:
    running_cycle(area)
    refused("assessment_clauses_unjudged", lambda: area.close_assessment(
        "AS-1", actor=ACTOR, at=NOW, conclusion="done"))
    judge_all(area)
    refused("finding_action_required", lambda: area.close_assessment(
        "AS-1", actor=ACTOR, at=NOW, conclusion="done"))
    answer(area, "CA-2", "F-CL-2")
    refused("finding_action_required", lambda: area.close_assessment(
        "AS-1", actor=ACTOR, at=NOW, conclusion="done"))
    answer(area, "CA-4", "F-CL-4")
    closed = area.close_assessment("AS-1", actor=ACTOR, at=NOW,
                                   conclusion="accredited with actions")
    assert closed.is_closed and closed.closed_at == NOW
    refused("invalid_assessment_transition", lambda: area.close_assessment(
        "AS-1", actor=ACTOR, at=NOW, conclusion="again"))
    score = area.score_for("AS-1")
    assert score.overall == Fraction(3, 5)
    groups = {group.clause_group: group.score for group in score.groups}
    assert groups == {"facilities": Fraction(1, 1), "governance": Fraction(1, 2),
                      "testing": Fraction(1, 2)}


def test_readiness_and_summary_from_store(area: AccreditationStore) -> None:
    before = area.readiness_for("STD-1", as_of=AS_OF)
    assert before.ready and before.score.overall is None
    running_cycle(area)
    judge_all(area)
    answer(area, "CA-2", "F-CL-2")
    answer(area, "CA-4", "F-CL-4")
    during = area.readiness_for("STD-1", as_of=AS_OF)
    assert during.blockers == ("open_major_finding:5.2",)
    assert during.score.assessment_id == "AS-1"
    later = area.readiness_for("STD-1", as_of=date(2027, 1, 15))
    assert later.blockers == ("open_major_finding:5.2", "overdue_action:CA-4")
    summary = area.summary(as_of=date(2027, 1, 15))
    assert (summary.standards, summary.ready_standards) == (1, 0)
    assert (summary.clauses, summary.mandatory_clauses) == (5, 3)
    assert summary.clauses_with_current_evidence == 5
    assert summary.open_major_findings == 1 and summary.overdue_actions == 1
    area.progress_action("CA-4", CapaStatus.DONE, actor=ACTOR, at=NOW)
    area.progress_action("CA-4", CapaStatus.VERIFIED, actor=ACTOR, at=NOW)
    assert area.readiness_for("STD-1", as_of=AS_OF).ready
    assert area.summary(as_of=AS_OF).ready_standards == 1


def test_every_mutation_audited_with_actor(judged: AccreditationStore,
                                           store: Store) -> None:
    area = judged
    answer(area, "CA-4", "F-CL-4")
    rows = store.query(
        "SELECT action, actor FROM audit_log WHERE entity_type LIKE 'accreditation%'")
    actions = {str(row["action"]) for row in rows}
    assert {"accreditation_standard.add", "accreditation_clause.add",
            "accreditation_evidence.add", "accreditation_assessment.add",
            "accreditation_assessment.start", "accreditation_finding.add",
            "accreditation_action.add"} <= actions
    assert {str(row["actor"]) for row in rows} == {ACTOR}
