"""Persistence for ABO/Rh discrepancy cases and resolution steps.

Classification is recomputed live from the stored grades and steps, so
a step recorded late changes the verdict without rewriting history.
Resolution is guarded here, not trusted from the caller: a group may
be signed off only when the live analysis already assigns it (a
concordant grouping, historical-plus-forward agreement, or a step
suggesting exactly that group).  Every write audits in its
transaction and requires an actor; list and overdue queries fetch
their rows in one query each, never per case.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from veinline import discrepancy as dc
from veinline.blood import BloodGroup
from veinline.failures import block
from veinline.repository import Repository
from veinline.timeutil import format_datetime
from veinline.validation import validate_page


class DiscrepancyStore(Repository):
    """Discrepancy cases, their steps, verdicts and SLA standing."""

    def open_case(self, case: dc.DiscrepancyCase, *, at: datetime,
                  actor: str) -> dc.DiscrepancyCase:
        with self._write(actor, at) as recorder:
            checked = dc.validate_case(replace(case, actor=recorder))
            if checked.status is not dc.CaseStatus.OPEN or checked.assigned_group:
                block("a new discrepancy case opens open and unassigned",
                      "discrepancy_case_not_open")
            self._require_new("discrepancy_cases", checked.case_id,
                              "duplicate_discrepancy_case")
            self._insert("discrepancy_cases", checked)
            analysis = dc.analyse(checked)
            self._audit_event(
                recorder, "discrepancy.case", checked.case_id,
                f"{checked.patient_ref} sample {checked.sample_id} forward "
                f"{analysis.forward_abo.value} reverse {analysis.reverse_abo.value} "
                f"{','.join(p.value for p in analysis.patterns)}")
        return checked

    def get_case(self, case_id: str) -> dc.DiscrepancyCase:
        return self._get("discrepancy_cases", case_id.strip(),
                         "discrepancy_case_not_found", dc.DiscrepancyCase)

    def list_cases(self, *, patient_ref: str | None = None,
                   status: dc.CaseStatus | None = None, limit: int = 100,
                   offset: int = 0) -> tuple[dc.DiscrepancyCase, ...]:
        validate_page(limit, offset)
        return self._page("discrepancy_cases",  # one paged query
                          {"patient_ref": patient_ref.strip() if patient_ref else None,
                           "status": status},
                          "opened_at, case_id", dc.DiscrepancyCase,
                          limit=limit, offset=offset)

    def steps(self, case_id: str) -> tuple[dc.ResolutionStep, ...]:
        self.get_case(case_id)
        return self._query_records(
            dc.ResolutionStep,
            "SELECT * FROM discrepancy_steps WHERE case_id = ?"
            " ORDER BY performed_at, step_id", (case_id.strip(),))

    def analysis(self, case_id: str) -> dc.Analysis:
        """The live classification and assignment verdict for a case."""
        return dc.analyse(self.get_case(case_id), self.steps(case_id))

    def _move(self, case: dc.DiscrepancyCase, target: dc.CaseStatus, *,
              at: datetime, recorder: str, detail: str,
              changes: dict[str, object] | None = None) -> dc.DiscrepancyCase:
        moved = dc.move_case(case, target, at=at)
        if changes:
            moved = replace(moved, **changes)  # type: ignore[arg-type]
        self._update("discrepancy_cases", moved.case_id, {
            "status": moved.status.value,
            "assigned_group": moved.assigned_group.value if moved.assigned_group else None,
            "resolution_basis": moved.resolution_basis,
            "resolved_at": format_datetime(moved.resolved_at) if moved.resolved_at else None,
            "closed_at": format_datetime(moved.closed_at) if moved.closed_at else None})
        self._audit_event(recorder, "discrepancy.status", moved.case_id, detail)
        return moved

    def begin(self, case_id: str, *, at: datetime, actor: str) -> dc.DiscrepancyCase:
        with self._write(actor, at) as recorder:
            return self._move(self.get_case(case_id), dc.CaseStatus.INVESTIGATING,
                              at=at, recorder=recorder, detail="investigation started")

    def record_step(self, step: dc.ResolutionStep, *, at: datetime,
                    actor: str) -> dc.ResolutionStep:
        """Record one resolution step; the first starts the investigation."""
        with self._write(actor, at) as recorder:
            case = self.get_case(step.case_id)
            if not case.status.accepts_steps:
                block(f"case {case.case_id} is {case.status.value} and "
                      "accepts no more resolution steps",
                      "discrepancy_case_not_accepting_steps")
            if at < case.opened_at:
                block("step moment precedes the case opening",
                      "discrepancy_step_before_opened")
            checked = dc.validate_step(replace(step, actor=recorder, performed_at=at))
            if self._exists("SELECT 1 FROM discrepancy_steps"
                            " WHERE case_id = ? AND kind = ?",
                            (checked.case_id, checked.kind.value)):
                block(f"step {checked.kind.value} already recorded for "
                      f"case {checked.case_id}", "duplicate_discrepancy_step")
            self._require_new("discrepancy_steps", checked.step_id,
                              "duplicate_discrepancy_step")
            self._insert("discrepancy_steps", checked)
            self._audit_event(
                recorder, "discrepancy.step", checked.case_id,
                f"{checked.kind.value} {checked.finding.value} suggests "
                f"{checked.suggested_group.value if checked.suggested_group else '-'}")
            if case.status is dc.CaseStatus.OPEN:
                self._move(case, dc.CaseStatus.INVESTIGATING, at=at,
                           recorder=recorder, detail="resolution started")
        return checked

    def resolve(self, case_id: str, group: BloodGroup, *, at: datetime,
                actor: str) -> dc.DiscrepancyCase:
        """Sign off the assigned group the live analysis already proves."""
        with self._write(actor, at) as recorder:
            case = self.get_case(case_id)
            analysis = self.analysis(case_id)
            if analysis.assigned_group is not group:
                block(f"case {case.case_id} does not prove group {group.value}; "
                      f"verdict is {analysis.assignment_basis}",
                      "discrepancy_group_not_proven")
            return self._move(
                case, dc.CaseStatus.RESOLVED, at=at, recorder=recorder,
                detail=f"resolved {group.value} by {analysis.assignment_basis}",
                changes={"assigned_group": group,
                         "resolution_basis": analysis.assignment_basis,
                         "resolved_at": at})

    def close(self, case_id: str, *, at: datetime,
                   actor: str) -> dc.DiscrepancyCase:
        with self._write(actor, at) as recorder:
            return self._move(self.get_case(case_id), dc.CaseStatus.CLOSED,
                              at=at, recorder=recorder, detail="case closed")

    def cancel(self, case_id: str, *, at: datetime,
                    actor: str) -> dc.DiscrepancyCase:
        with self._write(actor, at) as recorder:
            return self._move(self.get_case(case_id), dc.CaseStatus.CANCELLED,
                              at=at, recorder=recorder, detail="case cancelled")

    def overdue(self, *, now: datetime) -> tuple[dc.DiscrepancyCase, ...]:
        """Unresolved cases past their SLA clock, oldest first, one query."""
        rows = self._query_records(
            dc.DiscrepancyCase,
            "SELECT * FROM discrepancy_cases"
            " WHERE status IN ('open', 'investigating')"
            " ORDER BY opened_at, case_id")
        return tuple(case for case in rows if dc.sla(case, now=now).breached)
