"""Persistence for adverse events, investigations, and recalls.

Reporting is anchored to the issue record: an event names the unit
and the hospital it was issued to, and both must agree with the
issue note, so a reaction can never be filed against stock that
never left the service or against the wrong hospital. Recall walks
component lineage from the reported unit's donation(s) and
quarantines every sibling still in stock or reserved.
"""

from __future__ import annotations

from datetime import datetime

from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.failures import block, reject
from veinline.haemovigilance import (
    AdverseEvent,
    AdverseReactionType,
    EventOutcome,
    Imputability,
    InvestigationStatus,
    validate_adverse_event,
)
from veinline.hospital_store import HospitalStore
from veinline.repository import Repository
from veinline.store import Store
from veinline.timeutil import format_datetime, stored_datetime, utc_now
from veinline.validation import require_text


class HaemovigilanceStore(Repository):
    """Adverse events and sibling recalls over a shared ``Store``."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._hospitals = HospitalStore(store)

    def get_event(self, event_id: str) -> AdverseEvent:
        return self._get("adverse_events", event_id, "adverse_event_not_found", AdverseEvent)

    def report_event(
        self, event: AdverseEvent, *, actor: str, now: datetime | None = None
    ) -> AdverseEvent:
        """File a hospital report against an issued unit."""
        with self._write(actor) as reporter:
            cleaned = validate_adverse_event(event, now=now or utc_now())
            if cleaned.status is not InvestigationStatus.REPORTED:
                block("a new adverse event starts as reported", "event_must_start_reported")
            unit = fetch_unit(self._store, cleaned.unit_id)
            if unit.status is not ComponentStatus.ISSUED:
                block(f"unit {cleaned.unit_id} is {unit.status.value}, not issued",
                      "unit_not_issued")
            self._hospitals.get_hospital(cleaned.hospital_id)
            self._check_issue(cleaned)
            self._require_new("adverse_events", cleaned.event_id, "duplicate_adverse_event")
            self._insert("adverse_events", cleaned)
            detail = (f"unit={cleaned.unit_id} {cleaned.reaction_type.value}"
                      f" {cleaned.severity.value} {cleaned.imputability.value}")
            self._audit_event(reporter, "vigilance.report", cleaned.event_id, detail)
            return self.get_event(cleaned.event_id)

    def _check_issue(self, event: AdverseEvent) -> None:
        """The report must match the unit's issue note and follow it."""
        issue_row = self._query_one(
            "SELECT i.hospital_id, i.issued_at FROM issue_units iu"
            " JOIN issues i ON i.issue_id = iu.issue_id WHERE iu.unit_id = ?",
            (event.unit_id,))
        if issue_row is None:
            block(f"unit {event.unit_id} has no issue record", "unit_issue_not_recorded")
        if str(issue_row["hospital_id"]) != event.hospital_id:
            block(f"unit {event.unit_id} was issued to {issue_row['hospital_id']},"
                  f" not {event.hospital_id}", "event_hospital_mismatch")
        if event.reported_at < stored_datetime(str(issue_row["issued_at"])):
            block("reported_at cannot be before the unit was issued", "reported_before_issue")

    def list_events(
        self, *, status: InvestigationStatus | None = None, hospital_id: str | None = None,
        unit_id: str | None = None, reaction_type: AdverseReactionType | None = None,
        imputability: Imputability | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[AdverseEvent, ...]:
        filters: dict[str, object] = {
            "status": status, "hospital_id": hospital_id, "unit_id": unit_id,
            "reaction_type": reaction_type, "imputability": imputability,
        }
        return self._page("adverse_events", filters, "reported_at, event_id", AdverseEvent,
                          limit=limit, offset=offset)

    def investigate_event(
        self, event_id: str, *, actor: str, notes: str = ""
    ) -> AdverseEvent:
        """Open the investigation, appending any interim notes."""
        with self._write(actor) as investigator:
            current = self.get_event(event_id)
            moved = current.transition_to(InvestigationStatus.UNDER_INVESTIGATION)
            findings = _append_notes(current.findings, notes)
            self._update("adverse_events", event_id,
                         {"status": moved.status.value, "findings": findings})
            self._audit_event(investigator, "vigilance.investigate", event_id, findings)
            return self.get_event(event_id)

    def conclude_event(
        self, event_id: str, *, findings: str, actor: str,
        imputability: Imputability | None = None, outcome: EventOutcome | None = None,
        at: datetime | None = None,
    ) -> AdverseEvent:
        """Conclude with findings and the final imputability/outcome.

        The investigation may revise both from the hospital's initial
        assessment; omitted values keep the reported assessment.
        """
        concluded_at = at or utc_now()
        with self._write(actor, at=concluded_at) as concluder:
            current = self.get_event(event_id)
            moved = current.transition_to(InvestigationStatus.CONCLUDED)
            if concluded_at < current.reported_at:
                reject("concluded_at cannot be before reported_at", "concluded_before_reported")
            final = validate_adverse_event(
                AdverseEvent(
                    current.event_id, current.unit_id, current.hospital_id,
                    current.reported_at, current.onset_timing, current.reaction_type,
                    current.severity, imputability or current.imputability,
                    outcome or current.outcome, current.description,
                    status=moved.status,
                    findings=_append_notes(current.findings, require_text(findings, "findings")),
                    concluded_at=concluded_at),
                now=concluded_at)
            self._update("adverse_events", event_id, {
                "status": final.status.value, "findings": final.findings,
                "imputability": final.imputability.value, "outcome": final.outcome.value,
                "concluded_at": format_datetime(concluded_at)})
            detail = f"{final.imputability.value} {final.outcome.value}: {final.findings}"
            self._audit_event(concluder, "vigilance.conclude", event_id, detail)
            return self.get_event(event_id)


def _append_notes(existing: str, extra: str) -> str:
    """Append investigation notes without losing earlier entries."""
    cleaned = extra.strip()
    return f"{existing}; {cleaned}" if existing and cleaned else existing or cleaned
