"""Accreditation domain: catalogue, deadlines, exact scores, readiness."""

from __future__ import annotations

from datetime import date, datetime, timezone

from conftest import refused
from veinline import accreditation as ac
from veinline.quality import CapaStatus

EFFECTIVE = date(2026, 1, 1)
REVIEW = date(2028, 12, 31)
AS_OF = date(2026, 12, 24)


def make_standard(**changes: object) -> ac.Standard:
    values: dict[str, object] = {
        "standard_id": "STD-1", "title": "Transfusion Service Standard",
        "body": "National Accreditation Board", "version": "2026.1",
        "effective_on": EFFECTIVE, "review_due_on": REVIEW}
    values.update(changes)
    return ac.Standard(**values)  # type: ignore[arg-type]


def make_clause(clause_id: str = "CL-1", ref: str = "4.2.1", group: str = "governance",
                level: ac.RequirementLevel = ac.RequirementLevel.MANDATORY,
                **changes: object) -> ac.Clause:
    values: dict[str, object] = {
        "clause_id": clause_id, "standard_id": "STD-1", "clause_ref": ref,
        "clause_group": group, "title": "Quality manual", "requirement_level": level,
        "requirement": "A controlled quality manual shall be maintained."}
    values.update(changes)
    return ac.Clause(**values)  # type: ignore[arg-type]


def make_evidence(clause_id: str = "CL-1", **changes: object) -> ac.Evidence:
    values: dict[str, object] = {
        "evidence_id": f"EV-{clause_id}", "clause_id": clause_id,
        "kind": ac.EvidenceKind.DOCUMENT, "title": "Quality manual",
        "reference": "QM-001 v7", "collected_on": date(2026, 6, 1),
        "collected_by": "quality-lead", "expires_on": date(2027, 6, 1)}
    values.update(changes)
    return ac.Evidence(**values)  # type: ignore[arg-type]


def make_finding(clause_id: str, outcome: ac.FindingOutcome,
                 raised_on: date = date(2026, 12, 1)) -> ac.Finding:
    return ac.Finding(f"F-{clause_id}", "AS-1", clause_id, outcome, raised_on,
                      description="" if outcome is ac.FindingOutcome.CONFORMING
                      else "gap seen")


def test_standard_window_and_currency() -> None:
    standard = ac.validate_standard(make_standard(title="  Standard  "))
    assert standard.title == "Standard"
    assert standard.is_current_on(EFFECTIVE) and standard.is_current_on(REVIEW)
    assert not standard.is_current_on(date(2025, 12, 31))
    assert not standard.is_current_on(date(2029, 1, 1))
    refused("standard_window_inverted",
            lambda: ac.validate_standard(make_standard(review_due_on=EFFECTIVE)))
    refused("blank_body", lambda: ac.validate_standard(make_standard(body=" ")))


def test_clause_ref_shape_and_levels() -> None:
    clause = ac.validate_clause(make_clause())
    assert clause.is_mandatory and clause.clause_ref == "4.2.1"
    assert not make_clause(level=ac.RequirementLevel.ADVISORY).is_mandatory
    for bad in ("4..2", ".4", "4.", "clause 4", ""):
        refused("invalid_clause_ref",
                lambda bad=bad: ac.validate_clause(make_clause(ref=bad)))
    assert ac.RequirementLevel.parse("recommended") is ac.RequirementLevel.RECOMMENDED
    refused("unknown_requirement_level", lambda: ac.RequirementLevel.parse("optional"))


def test_evidence_currency_boundaries() -> None:
    evidence = ac.validate_evidence(make_evidence(notes="  filed  "))
    assert evidence.notes == "filed"
    assert evidence.is_current_on(date(2026, 6, 1))
    assert evidence.is_current_on(date(2027, 6, 1))  # expiry day still current
    assert not evidence.is_current_on(date(2026, 5, 31))  # not yet collected
    assert evidence.is_expired_on(date(2027, 6, 2))
    assert not evidence.is_current_on(date(2027, 6, 2))
    perpetual = make_evidence(expires_on=None)
    assert perpetual.is_current_on(date(2040, 1, 1))
    assert not perpetual.is_expired_on(date(2040, 1, 1))
    refused("evidence_expiry_inverted", lambda: ac.validate_evidence(
        make_evidence(expires_on=date(2026, 5, 31))))
    assert ac.EvidenceKind.parse("interview") is ac.EvidenceKind.INTERVIEW


def test_assessment_lifecycle_and_closure() -> None:
    cycle = ac.Assessment("AS-1", "STD-1", "assessor-1", date(2026, 12, 1))
    running = cycle.transition_to(ac.AssessmentStatus.IN_PROGRESS)
    closed = ac.validate_assessment(ac.Assessment(
        "AS-1", "STD-1", "assessor-1", date(2026, 12, 1),
        status=ac.AssessmentStatus.CLOSED, conclusion="accredited with actions",
        closed_at=datetime(2026, 12, 20, tzinfo=timezone.utc)))
    assert closed.is_closed and not running.is_closed
    refused("invalid_assessment_transition",
            lambda: cycle.transition_to(ac.AssessmentStatus.CLOSED))
    refused("invalid_assessment_transition",
            lambda: closed.transition_to(ac.AssessmentStatus.IN_PROGRESS))
    refused("closed_at_required", lambda: ac.validate_assessment(
        ac.Assessment("AS-1", "STD-1", "a", date(2026, 1, 1),
                      status=ac.AssessmentStatus.CLOSED, conclusion="done")))
    refused("conclusion_required", lambda: ac.validate_assessment(
        ac.Assessment("AS-1", "STD-1", "a", date(2026, 1, 1),
                      status=ac.AssessmentStatus.CLOSED,
                      closed_at=datetime(2026, 1, 2, tzinfo=timezone.utc))))
    refused("closed_at_on_open_assessment", lambda: ac.validate_assessment(
        ac.Assessment("AS-1", "STD-1", "a", date(2026, 1, 1),
                      closed_at=datetime(2026, 1, 2, tzinfo=timezone.utc))))


def test_action_deadlines_exact_by_severity() -> None:
    raised = date(2028, 2, 10)  # leap year: February carries 29 days
    assert ac.action_deadline(ac.FindingOutcome.MAJOR, raised) == date(2028, 3, 11)
    assert ac.action_deadline(ac.FindingOutcome.MINOR, raised) == date(2028, 5, 10)
    assert ac.action_deadline(ac.FindingOutcome.OBSERVATION, raised) == date(2028, 8, 8)
    refused("finding_conforming",
            lambda: ac.action_deadline(ac.FindingOutcome.CONFORMING, raised))
    assert make_finding("CL-1", ac.FindingOutcome.CONFORMING).due_on is None
    assert make_finding("CL-1", ac.FindingOutcome.MAJOR).due_on == date(2026, 12, 31)


def test_finding_and_action_validation() -> None:
    finding = make_finding("CL-1", ac.FindingOutcome.MINOR)
    assert ac.validate_finding(finding) == finding
    refused("finding_description_required", lambda: ac.validate_finding(
        ac.Finding("F-1", "AS-1", "CL-1", ac.FindingOutcome.MAJOR, AS_OF)))
    action = ac.CorrectiveAction("CA-1", finding.finding_id, "rewrite procedure",
                                 "quality-lead", date(2027, 3, 1))
    assert ac.validate_action(action, finding) == action
    refused("action_deadline_mismatch", lambda: ac.validate_action(
        ac.CorrectiveAction("CA-1", finding.finding_id, "x", "owner", date(2027, 3, 2)),
        finding))
    conforming = make_finding("CL-2", ac.FindingOutcome.CONFORMING)
    refused("finding_conforming", lambda: ac.validate_action(action, conforming))


def test_action_overdue_exact_days() -> None:
    action = ac.CorrectiveAction("CA-1", "F-1", "fix", "owner", date(2026, 12, 31))
    assert not action.is_overdue_on(date(2026, 12, 31))  # due day itself is in time
    assert action.days_overdue_on(date(2026, 12, 31)) == 0
    assert action.is_overdue_on(date(2027, 1, 15))
    assert action.days_overdue_on(date(2027, 1, 15)) == 15
    done = action.transition_to(CapaStatus.DONE)
    assert not done.is_overdue_on(date(2027, 2, 1))  # done meets the deadline
    assert done.transition_to(CapaStatus.VERIFIED).status is CapaStatus.VERIFIED
    refused("invalid_accreditation_action_transition",
            lambda: action.transition_to(CapaStatus.VERIFIED))
