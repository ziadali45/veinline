"""Persistence for accreditation standards, evidence and assessments.

Every mutation is one transaction with its audit row, actor required.
Lifecycle guards are checked against stored state here: clauses and
evidence attach only to a catalogue that exists, findings land only
while a cycle runs and judge each clause of its standard once, a
cycle closes only when every clause was judged and every minor or
major finding carries a corrective action, and an action's due date
is derived from its finding's severity, never typed in freehand.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime

from veinline import accreditation as ac
from veinline.failures import block
from veinline.quality import CapaStatus
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import format_datetime


@dataclass(frozen=True)
class AccreditationSummary:
    """Service-wide accreditation position on one date."""

    as_of: date
    standards: int
    ready_standards: int
    clauses: int
    mandatory_clauses: int
    clauses_with_current_evidence: int
    open_major_findings: int
    overdue_actions: int


class AccreditationStore(Repository):
    """Standards, clauses, evidence, assessment cycles, findings, actions."""

    def add_standard(self, standard: ac.Standard, *, actor: str) -> ac.Standard:
        checked = ac.validate_standard(standard)
        with self._write(actor) as registrar:
            self._require_new("accreditation_standards", checked.standard_id,
                              "duplicate_standard")
            self._insert("accreditation_standards", checked)
            detail = f"{checked.body} {checked.version}: {checked.title}"
            self._audit_event(registrar, "accreditation_standard.add",
                              checked.standard_id, detail)
        return self.get_standard(checked.standard_id)

    def get_standard(self, standard_id: str) -> ac.Standard:
        return self._get("accreditation_standards", standard_id.strip(),
                         "standard_not_found", ac.Standard)

    def list_standards(self, *, limit: int = 100,
                       offset: int = 0) -> tuple[ac.Standard, ...]:
        return self._page("accreditation_standards", {}, "standard_id", ac.Standard,
                          limit=limit, offset=offset)

    def add_clause(self, clause: ac.Clause, *, actor: str) -> ac.Clause:
        checked = ac.validate_clause(clause)
        with self._write(actor) as cataloguer:
            self.get_standard(checked.standard_id)
            self._require_new("accreditation_clauses", checked.clause_id, "duplicate_clause")
            if self._exists("SELECT 1 FROM accreditation_clauses"
                            " WHERE standard_id = ? AND clause_ref = ?",
                            (checked.standard_id, checked.clause_ref)):
                block(f"standard {checked.standard_id} already has clause"
                      f" {checked.clause_ref}", "duplicate_clause_ref")
            self._insert("accreditation_clauses", checked)
            detail = (f"{checked.standard_id} {checked.clause_ref}"
                      f" ({checked.clause_group}, {checked.requirement_level.value})"
                      f": {checked.title}")
            self._audit_event(cataloguer, "accreditation_clause.add", checked.clause_id, detail)
        return self.get_clause(checked.clause_id)

    def get_clause(self, clause_id: str) -> ac.Clause:
        return self._get("accreditation_clauses", clause_id.strip(),
                         "clause_not_found", ac.Clause)

    def clauses_for(self, standard_id: str, *,
                    clause_group: str | None = None) -> tuple[ac.Clause, ...]:
        self.get_standard(standard_id)
        return self._page("accreditation_clauses",
                          {"standard_id": standard_id.strip(),
                           "clause_group": clause_group},
                          "clause_group, clause_ref, clause_id", ac.Clause, limit=1000)

    def add_evidence(self, evidence: ac.Evidence, *, actor: str) -> ac.Evidence:
        checked = ac.validate_evidence(evidence)
        with self._write(actor) as filer:
            clause = self.get_clause(checked.clause_id)
            self._require_new("accreditation_evidence", checked.evidence_id,
                              "duplicate_evidence")
            self._insert("accreditation_evidence", checked)
            expiry = f" expires {checked.expires_on}" if checked.expires_on else ""
            detail = (f"clause {clause.clause_ref} {checked.kind.value}"
                      f" {checked.reference}{expiry}: {checked.title}")
            self._audit_event(filer, "accreditation_evidence.add",
                              checked.evidence_id, detail)
        return self.get_evidence(checked.evidence_id)

    def get_evidence(self, evidence_id: str) -> ac.Evidence:
        return self._get("accreditation_evidence", evidence_id.strip(),
                         "evidence_not_found", ac.Evidence)

    def evidence_for_standard(self, standard_id: str) -> tuple[ac.Evidence, ...]:
        self.get_standard(standard_id)
        rows = self._query("SELECT e.* FROM accreditation_evidence e"
            " JOIN accreditation_clauses c ON c.clause_id = e.clause_id"
            " WHERE c.standard_id = ? ORDER BY e.clause_id, e.collected_on, e.evidence_id",
            (standard_id.strip(),))
        return tuple(from_row(ac.Evidence, row) for row in rows)

    def list_evidence(self, *, clause_id: str | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[ac.Evidence, ...]:
        if clause_id is not None:
            self.get_clause(clause_id)
        return self._page("accreditation_evidence", {"clause_id": clause_id},
                          "collected_on, evidence_id", ac.Evidence, limit=limit, offset=offset)

    def add_assessment(self, assessment: ac.Assessment, *, actor: str) -> ac.Assessment:
        checked = ac.validate_assessment(assessment)
        if checked.status is not ac.AssessmentStatus.PLANNED:
            block("a new assessment cycle starts planned", "assessment_must_start_planned")
        with self._write(actor) as planner:
            standard = self.get_standard(checked.standard_id)
            if not self.clauses_for(standard.standard_id):
                block(f"standard {standard.standard_id} has no clauses to assess",
                      "standard_has_no_clauses")
            self._require_new("accreditation_assessments", checked.assessment_id,
                              "duplicate_assessment")
            self._insert("accreditation_assessments", checked)
            detail = f"{checked.standard_id} on {checked.scheduled_on}: {checked.assessor}"
            self._audit_event(planner, "accreditation_assessment.add",
                              checked.assessment_id, detail)
        return self.get_assessment(checked.assessment_id)

    def get_assessment(self, assessment_id: str) -> ac.Assessment:
        return self._get("accreditation_assessments", assessment_id.strip(),
                         "assessment_not_found", ac.Assessment)

    def list_assessments(self, *, standard_id: str | None = None,
                         status: ac.AssessmentStatus | None = None, limit: int = 100,
                         offset: int = 0) -> tuple[ac.Assessment, ...]:
        if standard_id is not None:
            self.get_standard(standard_id)
        return self._page("accreditation_assessments",
                          {"standard_id": standard_id, "status": status},
                          "scheduled_on, assessment_id", ac.Assessment, limit=limit, offset=offset)

    def start_assessment(self, assessment_id: str, *, actor: str,
                         at: datetime) -> ac.Assessment:
        with self._write(actor, at) as starter:
            cycle = self.get_assessment(assessment_id)
            moved = ac.validate_assessment(
                cycle.transition_to(ac.AssessmentStatus.IN_PROGRESS))
            self._update("accreditation_assessments", cycle.assessment_id,
                         {"status": moved.status.value})
            self._audit_event(starter, "accreditation_assessment.start",
                              cycle.assessment_id, cycle.standard_id)
        return moved

    def record_finding(self, finding: ac.Finding, *, actor: str) -> ac.Finding:
        checked = ac.validate_finding(finding)
        with self._write(actor) as assessor:
            cycle = self.get_assessment(checked.assessment_id)
            if cycle.status is not ac.AssessmentStatus.IN_PROGRESS:
                block(f"assessment {cycle.assessment_id} is {cycle.status.value};"
                      " findings land only while it runs", "assessment_not_in_progress")
            judged_clause = self.get_clause(checked.clause_id)
            if judged_clause.standard_id != cycle.standard_id:
                block(f"clause {judged_clause.clause_ref} belongs to"
                      f" {judged_clause.standard_id}, not {cycle.standard_id}",
                      "finding_clause_outside_standard")
            if checked.evidence_id is not None:
                evidence = self.get_evidence(checked.evidence_id)
                if evidence.clause_id != judged_clause.clause_id:
                    block(f"evidence {evidence.evidence_id} is for another clause",
                          "evidence_clause_mismatch")
            self._require_new("accreditation_findings", checked.finding_id,
                              "duplicate_finding")
            if self._exists("SELECT 1 FROM accreditation_findings"
                            " WHERE assessment_id = ? AND clause_id = ?",
                            (cycle.assessment_id, judged_clause.clause_id)):
                block(f"clause {judged_clause.clause_ref} is already judged in"
                      f" {cycle.assessment_id}", "clause_already_judged")
            self._insert("accreditation_findings", checked)
            detail = (f"{cycle.assessment_id} clause {judged_clause.clause_ref}"
                      f" {checked.outcome.value}: {checked.description}")
            self._audit_event(assessor, "accreditation_finding.add",
                              checked.finding_id, detail)
        return self.get_finding(checked.finding_id)

    def get_finding(self, finding_id: str) -> ac.Finding:
        return self._get("accreditation_findings", finding_id.strip(),
                         "finding_not_found", ac.Finding)

    def findings_for(self, assessment_id: str) -> tuple[ac.Finding, ...]:
        self.get_assessment(assessment_id)
        return self._page("accreditation_findings",
                          {"assessment_id": assessment_id.strip()},
                          "clause_id, finding_id", ac.Finding, limit=1000)

    def score_for(self, assessment_id: str) -> ac.ComplianceScore:
        cycle = self.get_assessment(assessment_id)
        return ac.compliance_score(cycle.standard_id, self.clauses_for(cycle.standard_id),
                                   self.findings_for(assessment_id),
                                   assessment_id=cycle.assessment_id)

    def add_action(self, action_id: str, finding_id: str, description: str, owner: str,
                   *, actor: str) -> ac.CorrectiveAction:
        """Answer a finding; the due date is its severity deadline."""
        with self._write(actor) as planner:
            finding = self.get_finding(finding_id)
            due = finding.due_on
            if due is None:
                block(f"finding {finding.finding_id} conforms; no action is owed",
                      "finding_conforming")
            checked = ac.validate_action(
                ac.CorrectiveAction(action_id, finding.finding_id, description, owner, due),
                finding)
            self._require_new("accreditation_actions", checked.action_id, "duplicate_action")
            self._insert("accreditation_actions", checked)
            detail = (f"{finding.finding_id} ({finding.outcome.value})"
                      f" due {checked.due_date}: {checked.description}")
            self._audit_event(planner, "accreditation_action.add", checked.action_id, detail)
        return self.get_action(checked.action_id)

    def get_action(self, action_id: str) -> ac.CorrectiveAction:
        return self._get("accreditation_actions", action_id.strip(),
                         "action_not_found", ac.CorrectiveAction)

    def list_actions(self, *, finding_id: str | None = None, limit: int = 100,
                     offset: int = 0) -> tuple[ac.CorrectiveAction, ...]:
        if finding_id is not None:
            self.get_finding(finding_id)
        return self._page("accreditation_actions", {"finding_id": finding_id},
                          "due_date, action_id", ac.CorrectiveAction, limit=limit, offset=offset)

    def progress_action(self, action_id: str, target: CapaStatus, *, actor: str,
                        at: datetime) -> ac.CorrectiveAction:
        with self._write(actor, at) as mover:
            action = self.get_action(action_id)
            moved = action.transition_to(target)
            self._update("accreditation_actions", action.action_id,
                         {"status": moved.status.value})
            detail = f"{action.status.value} -> {moved.status.value} due {action.due_date}"
            self._audit_event(mover, "accreditation_action.progress",
                              action.action_id, detail)
        return moved

    def overdue_actions(self, as_of: date) -> tuple[ac.CorrectiveAction, ...]:
        return self._action_rows(
            "SELECT * FROM accreditation_actions"
            " WHERE status IN ('planned', 'in_progress') AND due_date < ?"
            " ORDER BY due_date, action_id", (as_of.isoformat(),))

    def _action_rows(self, sql: str, params: tuple[object, ...],
                     ) -> tuple[ac.CorrectiveAction, ...]:
        return tuple(from_row(ac.CorrectiveAction, row) for row in self._query(sql, params))

    def close_assessment(self, assessment_id: str, *, actor: str, at: datetime,
                         conclusion: str) -> ac.Assessment:
        """Close a cycle once every clause is judged and answered.

        A minor or major finding without a corrective action keeps
        the cycle open: closing would file the nonconformity away
        with nobody owing the fix.
        """
        with self._write(actor, at) as closer:
            cycle = self.get_assessment(assessment_id)
            clauses = self.clauses_for(cycle.standard_id)
            findings = self.findings_for(assessment_id)
            judged = {finding.clause_id for finding in findings}
            unjudged = [clause.clause_ref for clause in clauses
                        if clause.clause_id not in judged]
            if unjudged:
                block(f"assessment {assessment_id} has unjudged clauses:"
                      f" {', '.join(unjudged)}", "assessment_clauses_unjudged")
            answered = {action.finding_id for action in self._actions_for_standard(
                cycle.standard_id)}
            unanswered = [finding.finding_id for finding in findings
                          if finding.outcome.is_nonconforming
                          and finding.finding_id not in answered]
            if unanswered:
                block("nonconforming findings without a corrective action:"
                      f" {', '.join(unanswered)}", "finding_action_required")
            closed = ac.validate_assessment(replace(
                cycle.transition_to(ac.AssessmentStatus.CLOSED),
                conclusion=conclusion.strip(), closed_at=at))
            self._update("accreditation_assessments", cycle.assessment_id, {
                "status": closed.status.value, "conclusion": closed.conclusion,
                "closed_at": format_datetime(at)})
            score = self.score_for(assessment_id)
            detail = f"score {score.overall} ({score.major} major, {score.minor} minor)"
            self._audit_event(closer, "accreditation_assessment.close",
                              cycle.assessment_id, f"{detail}: {closed.conclusion}")
        return self.get_assessment(assessment_id)

    def _actions_for_standard(self, standard_id: str) -> tuple[ac.CorrectiveAction, ...]:
        return self._action_rows(
            "SELECT a.* FROM accreditation_actions a"
            " JOIN accreditation_findings f ON f.finding_id = a.finding_id"
            " JOIN accreditation_assessments s ON s.assessment_id = f.assessment_id"
            " WHERE s.standard_id = ? ORDER BY a.due_date, a.action_id", (standard_id,))

    def readiness_for(self, standard_id: str, *, as_of: date) -> ac.Readiness:
        """Readiness from current evidence and the latest cycle's findings."""
        standard = self.get_standard(standard_id)
        cycles = self.list_assessments(standard_id=standard_id, limit=1000)
        latest = cycles[-1] if cycles else None
        findings = self.findings_for(latest.assessment_id) if latest else ()
        return ac.readiness(standard, self.clauses_for(standard_id),
                            self.evidence_for_standard(standard_id), findings,
                            self._actions_for_standard(standard_id), as_of=as_of,
                            assessment_id=latest.assessment_id if latest else None)

    def summary(self, *, as_of: date) -> AccreditationSummary:
        reports = [self.readiness_for(standard.standard_id, as_of=as_of)
                   for standard in self.list_standards(limit=1000)]
        return AccreditationSummary(
            as_of=as_of, standards=len(reports),
            ready_standards=sum(report.ready for report in reports),
            clauses=sum(report.clauses for report in reports),
            mandatory_clauses=sum(report.mandatory_clauses for report in reports),
            clauses_with_current_evidence=sum(
                report.clauses_with_current_evidence for report in reports),
            open_major_findings=sum(
                blocker.startswith("open_major_finding:")
                for report in reports for blocker in report.blockers),
            overdue_actions=len(self.overdue_actions(as_of)))
