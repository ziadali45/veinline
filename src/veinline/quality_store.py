"""Persistence for the quality management system.

Every mutation is one transaction: the record change and its audit
row commit together, and the actor is required, never defaulted.
Closure is checked here against the stored CAPA actions, so no
caller can close a nonconformance by asserting the actions are done.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from veinline.failures import block, reject
from veinline.quality import (
    CapaAction,
    CapaStatus,
    Nonconformance,
    NonconformanceSeverity,
    NonconformanceStatus,
    QualityArea,
    closure_refusal,
    validate_capa_action,
    validate_nonconformance,
)
from veinline.repository import Repository
from veinline.timeutil import format_datetime


class QualityStore(Repository):
    """Nonconformances, CAPA actions, and controlled documents."""

    def raise_nonconformance(self, record: Nonconformance, *, actor: str) -> Nonconformance:
        checked = validate_nonconformance(record)
        if checked.status is not NonconformanceStatus.OPEN:
            block("a new nonconformance starts open", "nonconformance_must_start_open")
        with self._write(actor, checked.reported_at) as raiser:
            self._require_new("nonconformances", checked.nonconformance_id,
                              "duplicate_nonconformance")
            self._insert("nonconformances", checked)
            detail = f"{checked.area.value}/{checked.severity.value}: {checked.description}"
            self._audit_event(raiser, "nonconformance.raise", checked.nonconformance_id, detail)
        return self.get_nonconformance(checked.nonconformance_id)

    def get_nonconformance(self, nonconformance_id: str) -> Nonconformance:
        return self._get("nonconformances", nonconformance_id, "nonconformance_not_found",
                         Nonconformance)

    def list_nonconformances(
        self, *, area: QualityArea | None = None, severity: NonconformanceSeverity | None = None,
        status: NonconformanceStatus | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[Nonconformance, ...]:
        filters: dict[str, object] = {"area": area, "severity": severity, "status": status}
        return self._page("nonconformances", filters, "reported_at, nonconformance_id",
                          Nonconformance, limit=limit, offset=offset)

    def investigate_nonconformance(
        self, nonconformance_id: str, *, actor: str, root_cause: str = "",
    ) -> Nonconformance:
        with self._write(actor) as investigator:
            current = self.get_nonconformance(nonconformance_id)
            moved = current.transition_to(NonconformanceStatus.UNDER_INVESTIGATION)
            if root_cause.strip():
                moved = replace(moved, root_cause=root_cause.strip())
            checked = validate_nonconformance(moved)
            self._update("nonconformances", nonconformance_id,
                         {"status": checked.status.value, "root_cause": checked.root_cause})
            detail = checked.root_cause or "investigation opened"
            self._audit_event(investigator, "nonconformance.investigate",
                              nonconformance_id, detail)
        return self.get_nonconformance(nonconformance_id)

    def capa_actions_for(self, nonconformance_id: str) -> tuple[CapaAction, ...]:
        self.get_nonconformance(nonconformance_id)
        return self._page("capa_actions", {"nonconformance_id": nonconformance_id},
                          "due_date, capa_id", CapaAction, limit=1000)

    def close_nonconformance(
        self, nonconformance_id: str, *, actor: str, at: datetime, root_cause: str = "",
    ) -> Nonconformance:
        with self._write(actor, at) as closer:
            current = self.get_nonconformance(nonconformance_id)
            if root_cause.strip():
                current = replace(current, root_cause=root_cause.strip())
            refusal = closure_refusal(current, self.capa_actions_for(nonconformance_id))
            if refusal is not None:
                block(f"{nonconformance_id} cannot close yet", refusal)
            closed = validate_nonconformance(replace(
                current.transition_to(NonconformanceStatus.CLOSED), closed_at=at))
            self._update("nonconformances", nonconformance_id, {
                "status": closed.status.value, "root_cause": closed.root_cause,
                "closed_at": format_datetime(at)})
            self._audit_event(closer, "nonconformance.close", nonconformance_id,
                              closed.root_cause)
        return self.get_nonconformance(nonconformance_id)

    def add_capa_action(self, action: CapaAction, *, actor: str) -> CapaAction:
        checked = validate_capa_action(action)
        if checked.status is not CapaStatus.PLANNED:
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
            if record.status is not NonconformanceStatus.CAPA_PLANNED:
                planned = validate_nonconformance(
                    record.transition_to(NonconformanceStatus.CAPA_PLANNED))
                self._update("nonconformances", record.nonconformance_id,
                             {"status": planned.status.value})
                self._audit_event(planner, "nonconformance.plan", record.nonconformance_id,
                                  checked.capa_id)
            detail = f"{checked.kind.value} for {checked.nonconformance_id}: {checked.description}"
            self._audit_event(planner, "capa.add", checked.capa_id, detail)
        return self.get_capa_action(checked.capa_id)

    def get_capa_action(self, capa_id: str) -> CapaAction:
        return self._get("capa_actions", capa_id, "capa_action_not_found", CapaAction)

    def progress_capa_action(
        self, capa_id: str, target: CapaStatus, *, actor: str, at: datetime,
    ) -> CapaAction:
        if target is CapaStatus.VERIFIED:
            reject("verify a CAPA action with its effectiveness check, not progress",
                   "capa_verify_required")
        with self._write(actor, at) as worker:
            moved = self.get_capa_action(capa_id).transition_to(target)
            if target is CapaStatus.DONE:
                moved = replace(moved, completed_at=at)
            checked = validate_capa_action(moved)
            self._update("capa_actions", capa_id, {
                "status": checked.status.value,
                "completed_at": format_datetime(at) if target is CapaStatus.DONE else None})
            self._audit_event(worker, "capa.progress", capa_id, checked.status.value)
        return self.get_capa_action(capa_id)

    def verify_capa_action(
        self, capa_id: str, *, actor: str, at: datetime, effectiveness_check: str,
    ) -> CapaAction:
        with self._write(actor, at) as verifier:
            moved = self.get_capa_action(capa_id).transition_to(CapaStatus.VERIFIED)
            checked = validate_capa_action(replace(
                moved, effectiveness_check=effectiveness_check.strip(),
                verified_at=at, verified_by=verifier))
            self._update("capa_actions", capa_id, {
                "status": checked.status.value,
                "effectiveness_check": checked.effectiveness_check,
                "verified_at": format_datetime(at), "verified_by": verifier})
            self._audit_event(verifier, "capa.verify", capa_id, checked.effectiveness_check)
        return self.get_capa_action(capa_id)
