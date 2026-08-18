"""Persistence for the quality management system.

Every mutation is one transaction: the record change and its audit
row commit together, and the actor is required, never defaulted.
Closure is checked here against the stored CAPA actions, so no
caller can close a nonconformance by asserting the actions are done.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

from veinline import quality as qa
from veinline.failures import block, block_if, reject
from veinline.records import from_row
from veinline.repository import Repository, page, sum_by
from veinline.timeutil import format_datetime


class QualityStore(Repository):
    """Nonconformances, CAPA actions, and controlled documents."""

    def raise_nonconformance(self, record: qa.Nonconformance, *, actor: str) -> qa.Nonconformance:
        checked = qa.validate_nonconformance(record)
        if checked.status is not qa.NonconformanceStatus.OPEN:
            block("a new nonconformance starts open", "nonconformance_must_start_open")
        with self._write(actor, checked.reported_at) as raiser:
            self._require_new("nonconformances", checked.nonconformance_id,
                              "duplicate_nonconformance")
            self._insert("nonconformances", checked)
            detail = f"{checked.area.value}/{checked.severity.value}: {checked.description}"
            self._audit_event(raiser, "nonconformance.raise", checked.nonconformance_id, detail)
        return self.get_nonconformance(checked.nonconformance_id)

    def get_nonconformance(self, nonconformance_id: str) -> qa.Nonconformance:
        return self._get("nonconformances", nonconformance_id, "nonconformance_not_found",
                         qa.Nonconformance)

    def list_nonconformances(
        self, *, area: qa.QualityArea | None = None,
        severity: qa.NonconformanceSeverity | None = None,
        status: qa.NonconformanceStatus | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[qa.Nonconformance, ...]:
        filters: dict[str, object] = {"area": area, "severity": severity, "status": status}
        return self._page("nonconformances", filters, "reported_at, nonconformance_id",
                          qa.Nonconformance, limit=limit, offset=offset)

    def investigate_nonconformance(
        self, nonconformance_id: str, *, actor: str, root_cause: str = "",
    ) -> qa.Nonconformance:
        with self._write(actor) as investigator:
            current = self.get_nonconformance(nonconformance_id)
            moved = current.transition_to(qa.NonconformanceStatus.UNDER_INVESTIGATION)
            if root_cause.strip():
                moved = replace(moved, root_cause=root_cause.strip())
            checked = qa.validate_nonconformance(moved)
            self._update("nonconformances", nonconformance_id,
                         {"status": checked.status.value, "root_cause": checked.root_cause})
            detail = checked.root_cause or "investigation opened"
            self._audit_event(investigator, "nonconformance.investigate",
                              nonconformance_id, detail)
        return self.get_nonconformance(nonconformance_id)

    def capa_actions_for(self, nonconformance_id: str) -> tuple[qa.CapaAction, ...]:
        self.get_nonconformance(nonconformance_id)
        return self._page("capa_actions", {"nonconformance_id": nonconformance_id},
                          "due_date, capa_id", qa.CapaAction, limit=1000)

    def close_nonconformance(
        self, nonconformance_id: str, *, actor: str, at: datetime, root_cause: str = "",
    ) -> qa.Nonconformance:
        with self._write(actor, at) as closer:
            current = self.get_nonconformance(nonconformance_id)
            if root_cause.strip():
                current = replace(current, root_cause=root_cause.strip())
            refusal = qa.closure_refusal(current, self.capa_actions_for(nonconformance_id))
            block_if(refusal, f"{nonconformance_id} cannot close yet")
            closed = qa.validate_nonconformance(replace(
                current.transition_to(qa.NonconformanceStatus.CLOSED), closed_at=at))
            self._update("nonconformances", nonconformance_id, {
                "status": closed.status.value, "root_cause": closed.root_cause,
                "closed_at": format_datetime(at)})
            self._audit_event(closer, "nonconformance.close", nonconformance_id,
                              closed.root_cause)
        return self.get_nonconformance(nonconformance_id)

    def add_capa_action(self, action: qa.CapaAction, *, actor: str) -> qa.CapaAction:
        checked = qa.validate_capa_action(action)
        if checked.status is not qa.CapaStatus.PLANNED:
            block("a new CAPA action starts planned", "capa_must_start_planned")
        with self._write(actor) as planner:
            record = self.get_nonconformance(checked.nonconformance_id)
            if record.is_closed:
                block(f"{record.nonconformance_id} is closed", "capa_on_closed_nonconformance")
            if not record.root_cause:
                block("record the root cause before planning CAPA", "root_cause_required")
            if checked.due_date < record.reported_at.date():
                reject("CAPA due_date cannot be before the nonconformance was reported",
                       "capa_due_before_reported")
            self._require_new("capa_actions", checked.capa_id, "duplicate_capa_action")
            self._insert("capa_actions", checked)
            if record.status is not qa.NonconformanceStatus.CAPA_PLANNED:
                planned = qa.validate_nonconformance(
                    record.transition_to(qa.NonconformanceStatus.CAPA_PLANNED))
                self._update("nonconformances", record.nonconformance_id,
                             {"status": planned.status.value})
                self._audit_event(planner, "nonconformance.plan", record.nonconformance_id,
                                  checked.capa_id)
            detail = f"{checked.kind.value} for {checked.nonconformance_id}: {checked.description}"
            self._audit_event(planner, "capa.add", checked.capa_id, detail)
        return self.get_capa_action(checked.capa_id)

    def get_capa_action(self, capa_id: str) -> qa.CapaAction:
        return self._get("capa_actions", capa_id, "capa_action_not_found", qa.CapaAction)

    def progress_capa_action(
        self, capa_id: str, target: qa.CapaStatus, *, actor: str, at: datetime,
    ) -> qa.CapaAction:
        if target is qa.CapaStatus.VERIFIED:
            reject("verify a CAPA action with its effectiveness check, not progress",
                   "capa_verify_required")
        with self._write(actor, at) as worker:
            moved = self.get_capa_action(capa_id).transition_to(target)
            if target is qa.CapaStatus.DONE:
                moved = replace(moved, completed_at=at)
            checked = qa.validate_capa_action(moved)
            self._update("capa_actions", capa_id, {
                "status": checked.status.value,
                "completed_at": format_datetime(at) if target is qa.CapaStatus.DONE else None})
            self._audit_event(worker, "capa.progress", capa_id, checked.status.value)
        return self.get_capa_action(capa_id)

    def verify_capa_action(
        self, capa_id: str, *, actor: str, at: datetime, effectiveness_check: str,
    ) -> qa.CapaAction:
        with self._write(actor, at) as verifier:
            moved = self.get_capa_action(capa_id).transition_to(qa.CapaStatus.VERIFIED)
            checked = qa.validate_capa_action(replace(
                moved, effectiveness_check=effectiveness_check.strip(),
                verified_at=at, verified_by=verifier))
            self._update("capa_actions", capa_id, {
                "status": checked.status.value,
                "effectiveness_check": checked.effectiveness_check,
                "verified_at": format_datetime(at), "verified_by": verifier})
            self._audit_event(verifier, "capa.verify", capa_id, checked.effectiveness_check)
        return self.get_capa_action(capa_id)

    def register_document(self, document: qa.DocumentRecord, *, actor: str) -> qa.DocumentRecord:
        checked = qa.validate_document(document)
        if checked.status is qa.DocumentStatus.SUPERSEDED:
            block("a new document starts draft or effective",
                  "document_must_not_start_superseded")
        if checked.supersedes_id is not None:
            block("supersede the old version so it leaves effect in the same step",
                  "document_supersedes_via_supersede")
        with self._write(actor) as registrar:
            self._insert_document(registrar, checked, f"{checked.title} v{checked.version}")
        return self.get_document(checked.document_id)

    def _insert_document(self, actor: str, checked: qa.DocumentRecord, detail: str) -> None:
        self._require_new("quality_documents", checked.document_id, "duplicate_document")
        self._insert("quality_documents", checked)
        self._audit_event(actor, "document.add", checked.document_id, detail)

    def get_document(self, document_id: str) -> qa.DocumentRecord:
        return self._get("quality_documents", document_id, "document_not_found", qa.DocumentRecord)

    def list_documents(
        self, *, status: qa.DocumentStatus | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[qa.DocumentRecord, ...]:
        return self._page("quality_documents", {"status": status},
                          "review_due_date, document_id", qa.DocumentRecord,
                          limit=limit, offset=offset)

    def supersede_document(
        self, document_id: str, replacement: qa.DocumentRecord, *, actor: str,
    ) -> qa.DocumentRecord:
        checked = qa.validate_document(replace(replacement, supersedes_id=document_id))
        if checked.status is not qa.DocumentStatus.EFFECTIVE:
            block("the superseding version takes effect immediately",
                  "superseding_document_must_be_effective")
        with self._write(actor) as registrar:
            current = self.get_document(document_id)
            retired = current.transition_to(qa.DocumentStatus.SUPERSEDED)
            if current.effective_date is not None and checked.effective_date is not None \
                    and checked.effective_date < current.effective_date:
                reject("the new version cannot take effect before the version it replaces",
                       "superseding_effective_before_current")
            detail = f"{checked.title} v{checked.version} supersedes {document_id}"
            self._insert_document(registrar, checked, detail)
            self._update("quality_documents", document_id, {"status": retired.status.value})
            self._audit_event(registrar, "document.supersede", document_id, checked.document_id)
        return self.get_document(checked.document_id)

    def overdue_report(self, on: date) -> qa.OverdueReport:
        """CAPA past due unverified plus effective documents past review."""
        capa_rows = page(self._store, "capa_actions",
                         [("status != ?", qa.CapaStatus.VERIFIED.value),
                          ("due_date < ?", on.isoformat())],
                         "due_date, capa_id", (1000, 0))
        document_rows = page(self._store, "quality_documents",
                             [("status = ?", qa.DocumentStatus.EFFECTIVE.value),
                              ("review_due_date < ?", on.isoformat())],
                             "review_due_date, document_id", (1000, 0))
        return qa.OverdueReport(
            on=on,
            capa_actions=tuple(from_row(qa.CapaAction, row) for row in capa_rows),
            documents=tuple(from_row(qa.DocumentRecord, row) for row in document_rows))

    def quality_summary(self, on: date) -> qa.QualitySummary:
        grouped_queries = {
            "area": "SELECT area, COUNT(*) AS n FROM nonconformances GROUP BY area",
            "severity": "SELECT severity, COUNT(*) AS n FROM nonconformances GROUP BY severity",
            "status": "SELECT status, COUNT(*) AS n FROM nonconformances GROUP BY status",
        }

        def grouped(column: str) -> dict[str, int]:
            return sum_by(self._query(grouped_queries[column]), column)

        def filled(counts: dict[str, int], values: list[str]) -> dict[str, int]:
            return {value: counts.get(value, 0) for value in values}

        overdue = self.overdue_report(on)
        return qa.QualitySummary(
            by_area=filled(grouped("area"), [area.value for area in qa.QualityArea]),
            by_severity=filled(grouped("severity"),
                               [level.value for level in qa.NonconformanceSeverity]),
            by_status=filled(grouped("status"),
                             [state.value for state in qa.NonconformanceStatus]),
            unverified_capa=self._count(
                "SELECT COUNT(*) FROM capa_actions WHERE status != ?",
                (qa.CapaStatus.VERIFIED.value,)),
            overdue_capa=len(overdue.capa_actions),
            effective_documents=self._count_where(
                "quality_documents", "status", qa.DocumentStatus.EFFECTIVE.value),
            overdue_document_reviews=len(overdue.documents))
