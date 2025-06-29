"""Accreditation and standards compliance.

A standard is a catalogue of clauses issued by an accrediting body;
each clause carries its reference in that standard (``4.2.1``), the
clause group it is scored under, and a requirement level. Evidence
records hang off clauses and go stale on their expiry date, so
readiness is judged on current evidence, never on a folder that was
complete once. An assessment cycle judges every clause of a standard
once -- conforming, observation, minor or major -- and compliance is
an exact fraction per clause group, pooled for the whole standard.
Nonconforming findings carry corrective actions whose deadline is
fixed by severity, so an overdue action is a date comparison, not an
opinion. This is the external-standard counterpart of the internal
clinical audit cycles and quality CAPA records.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date

from veinline import validation
from veinline.failures import reject

_CLAUSE_REF = re.compile(r"^[A-Za-z0-9]+(\.[A-Za-z0-9]+)*$")


class RequirementLevel(validation.ParseableEnum):
    """How hard a clause binds: mandatory blocks readiness, the rest advise."""

    MANDATORY = "mandatory"
    RECOMMENDED = "recommended"
    ADVISORY = "advisory"

    @classmethod
    def parse(cls, text: str) -> RequirementLevel:
        return validation.parse_enum(cls, text, field="requirement_level")


class EvidenceKind(validation.ParseableEnum):
    DOCUMENT = "document"
    RECORD = "record"
    OBSERVATION = "observation"
    INTERVIEW = "interview"
    MEASUREMENT = "measurement"

    @classmethod
    def parse(cls, text: str) -> EvidenceKind:
        return validation.parse_enum(cls, text, field="evidence_kind")


@dataclass(frozen=True)
class Standard:
    """One issued standard the service is accredited against."""

    standard_id: str
    title: str
    body: str
    version: str
    effective_on: date
    review_due_on: date

    def is_current_on(self, on: date) -> bool:
        """In force on ``on``: effective already, review not yet due."""
        return self.effective_on <= on <= self.review_due_on


def validate_standard(standard: Standard) -> Standard:
    """Return a normalised standard, refusing an incoherent issue window."""
    if standard.review_due_on <= standard.effective_on:
        reject("review_due_on must fall after effective_on", "standard_window_inverted")
    return replace(
        standard,
        standard_id=validation.require_identifier(standard.standard_id, "standard_id"),
        title=validation.require_text(standard.title, "title"),
        body=validation.require_text(standard.body, "body"),
        version=validation.require_text(standard.version, "version"))


@dataclass(frozen=True)
class Clause:
    """One numbered requirement of a standard, scored under its group."""

    clause_id: str
    standard_id: str
    clause_ref: str
    clause_group: str
    title: str
    requirement_level: RequirementLevel
    requirement: str

    @property
    def is_mandatory(self) -> bool:
        return self.requirement_level is RequirementLevel.MANDATORY


def validate_clause(clause: Clause) -> Clause:
    """Normalise a clause; its ref must read like a standard's numbering."""
    ref = clause.clause_ref.strip()
    if not _CLAUSE_REF.match(ref):
        reject(f"clause_ref {clause.clause_ref!r} is not a dotted clause reference",
               "invalid_clause_ref")
    return replace(
        clause,
        clause_id=validation.require_identifier(clause.clause_id, "clause_id"),
        standard_id=validation.require_identifier(clause.standard_id, "standard_id"),
        clause_ref=ref,
        clause_group=validation.require_identifier(clause.clause_group, "clause_group"),
        title=validation.require_text(clause.title, "title"),
        requirement=validation.require_text(clause.requirement, "requirement"))


@dataclass(frozen=True)
class Evidence:
    """One item of evidence for a clause, current until it expires.

    ``reference`` points at the controlled document, record set or
    observation note itself; this record is the accreditation index
    entry, not a copy of the evidence. Evidence with no expiry (a
    constitution, a licence) stays current until superseded by a
    newer item for the same clause.
    """

    evidence_id: str
    clause_id: str
    kind: EvidenceKind
    title: str
    reference: str
    collected_on: date
    collected_by: str
    expires_on: date | None = None
    notes: str = ""

    def is_current_on(self, on: date) -> bool:
        """Collected by ``on`` and not yet expired on it (expiry inclusive)."""
        return self.collected_on <= on and (self.expires_on is None or on <= self.expires_on)

    def is_expired_on(self, on: date) -> bool:
        return self.expires_on is not None and on > self.expires_on


def validate_evidence(evidence: Evidence) -> Evidence:
    """Normalise evidence, refusing expiry before it was collected."""
    if evidence.expires_on is not None and evidence.expires_on < evidence.collected_on:
        reject("expires_on must not precede collected_on", "evidence_expiry_inverted")
    return replace(
        evidence,
        evidence_id=validation.require_identifier(evidence.evidence_id, "evidence_id"),
        clause_id=validation.require_identifier(evidence.clause_id, "clause_id"),
        title=validation.require_text(evidence.title, "title"),
        reference=validation.require_text(evidence.reference, "reference"),
        collected_by=validation.require_text(evidence.collected_by, "collected_by"),
        notes=evidence.notes.strip())
