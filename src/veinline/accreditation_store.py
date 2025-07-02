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

from dataclasses import dataclass
from datetime import date

from veinline import accreditation as ac
from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository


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
        with self._write(actor) as creator:
            self._require_new("accreditation_standards", checked.standard_id,
                              "duplicate_standard")
            self._insert("accreditation_standards", checked)
            detail = f"{checked.body} {checked.version}: {checked.title}"
            self._audit_event(creator, "accreditation_standard.add",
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
        with self._write(actor) as creator:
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
            self._audit_event(creator, "accreditation_clause.add", checked.clause_id, detail)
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
        with self._write(actor) as creator:
            clause = self.get_clause(checked.clause_id)
            self._require_new("accreditation_evidence", checked.evidence_id,
                              "duplicate_evidence")
            self._insert("accreditation_evidence", checked)
            expiry = f" expires {checked.expires_on}" if checked.expires_on else ""
            detail = (f"clause {clause.clause_ref} {checked.kind.value}"
                      f" {checked.reference}{expiry}: {checked.title}")
            self._audit_event(creator, "accreditation_evidence.add",
                              checked.evidence_id, detail)
        return self.get_evidence(checked.evidence_id)

    def get_evidence(self, evidence_id: str) -> ac.Evidence:
        return self._get("accreditation_evidence", evidence_id.strip(),
                         "evidence_not_found", ac.Evidence)

    def evidence_for_standard(self, standard_id: str) -> tuple[ac.Evidence, ...]:
        self.get_standard(standard_id)
        rows = self._query(
            "SELECT e.* FROM accreditation_evidence e"
            " JOIN accreditation_clauses c ON c.clause_id = e.clause_id"
            " WHERE c.standard_id = ? ORDER BY e.clause_id, e.collected_on, e.evidence_id",
            (standard_id.strip(),))
        return tuple(from_row(ac.Evidence, row) for row in rows)

    def list_evidence(self, *, clause_id: str | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[ac.Evidence, ...]:
        if clause_id is not None:
            self.get_clause(clause_id)
        return self._page("accreditation_evidence", {"clause_id": clause_id},
                          "collected_on, evidence_id", ac.Evidence,
                          limit=limit, offset=offset)
