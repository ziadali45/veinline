"""Persistence for the quality management system.

Every mutation is one transaction: the record change and its audit
row commit together, and the actor is required, never defaulted.
Closure is checked here against the stored CAPA actions, so no
caller can close a nonconformance by asserting the actions are done.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from veinline.failures import block
from veinline.quality import (
    CapaAction,
    Nonconformance,
    NonconformanceSeverity,
    NonconformanceStatus,
    QualityArea,
    closure_refusal,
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
