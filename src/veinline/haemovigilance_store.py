"""Persistence for adverse events, investigations, and recalls.

Reporting is anchored to the issue record: an event names the unit
and the hospital it was issued to, and both must agree with the
issue note, so a reaction can never be filed against stock that
never left the service or against the wrong hospital. Recall walks
component lineage from the reported unit's donation(s) and
quarantines every sibling still in stock or reserved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.component_records import fetch_unit, trace_unit
from veinline.components import ComponentStatus
from veinline.failures import block, reject
from veinline.haemovigilance import (
    AdverseEvent,
    AdverseReactionType,
    EventOutcome,
    Imputability,
    InvestigationStatus,
    Recall,
    RecallDecision,
    RecalledUnit,
    recall_decision,
    validate_adverse_event,
)
from veinline.hospital_store import HospitalStore
from veinline.records import from_row
from veinline.repository import Repository
from veinline.store import Store
from veinline.timeutil import format_datetime, stored_datetime, utc_now
from veinline.validation import require_identifier, require_text


@dataclass(frozen=True)
class IssuedSibling:
    """A sibling already issued elsewhere: notify, cannot quarantine."""

    unit_id: str
    order_id: str | None
    hospital_id: str | None


@dataclass(frozen=True)
class RecallReport:
    """Outcome of one recall decision against an adverse event."""

    event: AdverseEvent
    decision: RecallDecision
    recall: Recall | None
    quarantined: tuple[RecalledUnit, ...] = ()
    already_quarantined: tuple[str, ...] = ()
    issued_siblings: tuple[IssuedSibling, ...] = ()

    @property
    def affected_order_ids(self) -> tuple[str, ...]:
        orders = {unit.order_id for unit in self.quarantined if unit.order_id}
        orders |= {sibling.order_id for sibling in self.issued_siblings if sibling.order_id}
        return tuple(sorted(orders))

    @property
    def affected_hospital_ids(self) -> tuple[str, ...]:
        hospitals = {unit.hospital_id for unit in self.quarantined if unit.hospital_id}
        hospitals |= {s.hospital_id for s in self.issued_siblings if s.hospital_id}
        return tuple(sorted(hospitals))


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

    def recall_siblings(
        self, event_id: str, *, actor: str, recall_id: str | None = None,
        at: datetime | None = None,
    ) -> RecallReport:
        """Apply the recall decision to sibling units of the donation.

        Available/reserved siblings are quarantined (a reservation is
        cancelled and its order/hospital recorded for notification);
        already-held siblings are listed, issued siblings are listed
        with their order/hospital to notify, and terminal or consumed
        siblings need nothing. When the decision is no recall, the
        decision itself is audited and nothing moves.
        """
        initiated_at = at or utc_now()
        with self._write(actor, at=initiated_at) as recaller:
            event = self.get_event(event_id)
            decision = recall_decision(event)
            if not decision.required:
                self._audit_event(recaller, "vigilance.recall_not_required", event_id,
                                  decision.reason)
                return RecallReport(event=event, decision=decision, recall=None)
            if self._exists("SELECT 1 FROM recalls WHERE event_id = ?", (event_id,)):
                block(f"event {event_id} already has a recall", "recall_already_initiated")
            recall = Recall(require_identifier(recall_id or f"REC-{event_id}", "recall_id"),
                            event_id, initiated_at, recaller, decision.reason)
            self._require_new("recalls", recall.recall_id, "duplicate_recall")
            self._insert("recalls", recall)
            quarantined, held, issued = self._quarantine_siblings(event, recall, recaller)
            detail = (f"recall={recall.recall_id} {decision.reason}"
                      f" quarantined={len(quarantined)} issued_siblings={len(issued)}")
            self._audit_event(recaller, "vigilance.recall", event_id, detail)
            return RecallReport(event=event, decision=decision, recall=recall,
                                quarantined=tuple(quarantined),
                                already_quarantined=tuple(held), issued_siblings=tuple(issued))

    def find_recall(self, event_id: str) -> tuple[Recall, tuple[RecalledUnit, ...]] | None:
        """The stored recall for an event and its quarantined units."""
        self.get_event(event_id)
        recall_row = self._query_one("SELECT * FROM recalls WHERE event_id = ?", (event_id,))
        if recall_row is None:
            return None
        recall = from_row(Recall, recall_row)
        unit_rows = self._query(
            "SELECT * FROM recall_units WHERE recall_id = ? ORDER BY unit_id",
            (recall.recall_id,))
        return recall, tuple(from_row(RecalledUnit, row) for row in unit_rows)

    def _sibling_rows(self, event: AdverseEvent) -> list[tuple[str, str]]:
        """(unit_id, status) for every other unit of the donation(s).

        Lineage is followed through ``component_parents`` so split
        children and pools containing the donation's material count as
        siblings, not only units carrying the donation id directly.
        """
        donations = trace_unit(self._store, event.unit_id).source_donation_ids
        if not donations:
            block(f"unit {event.unit_id} has no source donation", "recall_lineage_unknown")
        marks = ", ".join("?" for _ in donations)
        rows = self._query(
            "WITH RECURSIVE lineage (unit_id) AS ("
            f" SELECT unit_id FROM component_units WHERE donation_id IN ({marks})"
            " UNION SELECT cp.child_unit_id FROM component_parents cp"
            " JOIN lineage ON lineage.unit_id = cp.parent_unit_id)"
            " SELECT u.unit_id, u.status FROM component_units u"
            " WHERE u.unit_id IN (SELECT unit_id FROM lineage) AND u.unit_id != ?"
            " ORDER BY u.unit_id",
            (*donations, event.unit_id))
        return [(str(row["unit_id"]), str(row["status"])) for row in rows]

    def _quarantine_siblings(
        self, event: AdverseEvent, recall: Recall, actor: str
    ) -> tuple[list[RecalledUnit], list[str], list[IssuedSibling]]:
        quarantined: list[RecalledUnit] = []
        held: list[str] = []
        issued: list[IssuedSibling] = []
        for unit_id, status in self._sibling_rows(event):
            if status in ("available", "reserved"):
                quarantined.append(self._quarantine_one(recall, unit_id, status, actor))
            elif status in ("quarantined", "return_quarantine"):
                held.append(unit_id)
            elif status == "issued":
                issued.append(self._issued_sibling(unit_id))
        return quarantined, held, issued

    def _quarantine_one(
        self, recall: Recall, unit_id: str, previous_status: str, actor: str
    ) -> RecalledUnit:
        allocation_id = order_id = hospital_id = None
        if previous_status == "reserved":
            allocation_id, order_id, hospital_id = self._cancel_reservation(
                recall, unit_id, actor)
        moved = self._update_guarded("component_units", unit_id, {"status": "quarantined"},
                                     ("status", previous_status))
        if moved != 1:
            block(f"sibling unit {unit_id} changed during recall", "recall_unit_changed")
        recalled = RecalledUnit(recall.recall_id, unit_id, previous_status,
                                recall.initiated_at, allocation_id, order_id, hospital_id)
        self._execute(
            "INSERT INTO recall_units (recall_id, unit_id, previous_status, quarantined_at,"
            " allocation_id, order_id, hospital_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (recall.recall_id, unit_id, previous_status,
             format_datetime(recall.initiated_at), allocation_id, order_id, hospital_id))
        self._audit(actor, "unit.quarantine", "component_unit", unit_id,
                    f"recall={recall.recall_id} event={recall.event_id} {recall.reason}")
        return recalled

    def _cancel_reservation(
        self, recall: Recall, unit_id: str, actor: str
    ) -> tuple[str | None, str | None, str | None]:
        row = self._query_one(
            "SELECT a.allocation_id, a.order_id, o.hospital_id FROM allocations a"
            " JOIN hospital_orders o ON o.order_id = a.order_id"
            " WHERE a.unit_id = ? AND a.status = 'reserved'", (unit_id,))
        if row is None:
            return None, None, None
        allocation_id, order_id = str(row["allocation_id"]), str(row["order_id"])
        self._update("allocations", allocation_id, {
            "status": "released", "released_at": format_datetime(recall.initiated_at),
            "release_reason": f"recall {recall.recall_id} event {recall.event_id}"})
        self._audit_event(actor, "allocation.released", allocation_id,
                          f"recall={recall.recall_id} unit={unit_id}")
        return allocation_id, order_id, str(row["hospital_id"])

    def _issued_sibling(self, unit_id: str) -> IssuedSibling:
        row = self._query_one(
            "SELECT i.order_id, i.hospital_id FROM issue_units iu"
            " JOIN issues i ON i.issue_id = iu.issue_id WHERE iu.unit_id = ?", (unit_id,))
        if row is None:
            return IssuedSibling(unit_id, None, None)
        return IssuedSibling(unit_id, str(row["order_id"]), str(row["hospital_id"]))


def _append_notes(existing: str, extra: str) -> str:
    """Append investigation notes without losing earlier entries."""
    cleaned = extra.strip()
    return f"{existing}; {cleaned}" if existing and cleaned else existing or cleaned
