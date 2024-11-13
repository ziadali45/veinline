"""Persistence for recipients, transfusions, and vein-to-vein trace.

Recording a transfusion derives hospital, order, issue, and
allocation from the issue records: the caller names only the unit,
the recipient, when, the outcome, and the volume. A unit transfuses
at most once, only while issued, only to the patient its order line
named, and only when group-compatible with the registered recipient
— the checks that make the resulting chain trustworthy for lookback.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime

from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.failures import block, missing, reject
from veinline.recipients import (
    Recipient,
    TransfusionOutcome,
    TransfusionRecord,
    validate_recipient,
    validate_transfusion,
)
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import stored_datetime, utc_now
from veinline.validation import validate_page


@dataclass(frozen=True)
class UnitTrace:
    """Vein-to-vein chain for one unit; absent links are ``None``."""

    unit_id: str
    donation_id: str | None
    donor_id: str | None
    component_type: ComponentType
    blood_group: BloodGroup
    status: ComponentStatus
    parent_unit_id: str | None
    donation_components: tuple[str, ...]
    allocation_id: str | None = None
    order_id: str | None = None
    hospital_id: str | None = None
    issue_id: str | None = None
    issued_at: datetime | None = None
    recipient_ref: str | None = None
    transfusion_id: str | None = None
    transfused_at: datetime | None = None
    outcome: TransfusionOutcome | None = None


@dataclass(frozen=True)
class DonorTraceEntry:
    """One unit from one donation, and where it ended up."""

    donation_id: str
    unit_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    status: ComponentStatus
    hospital_id: str | None = None
    recipient_ref: str | None = None
    transfused_at: datetime | None = None
    outcome: TransfusionOutcome | None = None


@dataclass(frozen=True)
class DonorTrace:
    """Forward trace from a donor for lookback: donations to recipients."""

    donor_id: str
    entries: tuple[DonorTraceEntry, ...]


def _text_or_none(row: sqlite3.Row | None, key: str) -> str | None:
    return None if row is None or row[key] is None else str(row[key])


def _moment_or_none(row: sqlite3.Row | None, key: str) -> datetime | None:
    text = _text_or_none(row, key)
    return stored_datetime(text) if text else None


class RecipientStore(Repository):
    """Recipients and their transfusion records over a shared store."""

    def register_recipient(self, recipient: Recipient, *, actor: str) -> Recipient:
        cleaned = validate_recipient(recipient)
        with self._write(actor, at=cleaned.registered_at) as registrar:
            self._require_new("recipients", cleaned.recipient_ref, "duplicate_recipient")
            stored = replace(cleaned, registered_by=registrar)
            self._insert("recipients", stored)
            antibodies = ",".join(stored.known_antibodies) or "none recorded"
            self._audit_event(registrar, "recipient.register", stored.recipient_ref,
                              f"{stored.blood_group.value} antibodies: {antibodies}")
        return stored

    def get_recipient(self, recipient_ref: str) -> Recipient:
        return self._get("recipients", recipient_ref, "recipient_not_found", Recipient)

    def list_recipients(self, *, blood_group: BloodGroup | None = None,
                        antibody_history: bool | None = None, limit: int = 100,
                        offset: int = 0) -> tuple[Recipient, ...]:
        return self._page("recipients", {"blood_group": blood_group,
                                         "antibody_history": antibody_history},
                          "recipient_ref", Recipient, limit=limit, offset=offset)

    def _latest_issue(self, unit_id: str) -> sqlite3.Row | None:
        return self._query_one(
            "SELECT i.issue_id, i.order_id, i.hospital_id, i.issued_at,"
            " iu.allocation_id, ol.patient_ref FROM issue_units iu"
            " JOIN issues i ON i.issue_id = iu.issue_id"
            " JOIN order_lines ol ON ol.line_id = iu.line_id"
            " WHERE iu.unit_id = ? ORDER BY i.issued_at DESC, i.issue_id DESC LIMIT 1",
            (unit_id,))

    def record_transfusion(self, unit_id: str, recipient_ref: str, *, actor: str,
                           transfused_at: datetime | None = None,
                           outcome: TransfusionOutcome = TransfusionOutcome.COMPLETED,
                           volume_ml: int, transfusion_id: str | None = None,
                           notes: str = "") -> TransfusionRecord:
        at = transfused_at or utc_now()
        with self._write(actor, at=at) as recorder:
            recipient = self.get_recipient(recipient_ref)
            unit = fetch_unit(self._store, unit_id)
            if self._exists("SELECT 1 FROM transfusions WHERE unit_id = ?", (unit_id,)):
                block(f"unit {unit_id} already has a transfusion record",
                      "unit_already_transfused")
            issue = self._latest_issue(unit_id)
            if issue is None or unit.status is not ComponentStatus.ISSUED:
                block(f"unit {unit_id} is {unit.status.value}, not issued to a hospital",
                      "unit_not_issued")
            issued_at = stored_datetime(str(issue["issued_at"]))
            if at < issued_at:
                block(f"transfusion at {at.isoformat()} precedes issue {issue['issue_id']}"
                      f" at {issued_at.isoformat()}", "transfusion_before_issue")
            if at > unit.expires_at:
                block(f"unit {unit_id} expired at {unit.expires_at.isoformat()}",
                      "transfusion_after_expiry")
            if str(issue["patient_ref"]) != recipient.recipient_ref:
                block(f"unit {unit_id} was issued for {issue['patient_ref']},"
                      f" not {recipient.recipient_ref}", "recipient_mismatch")
            if not compatible(unit.blood_group, recipient.blood_group, unit.component_type):
                block(f"{unit.blood_group.value} {unit.component_type.value} is incompatible"
                      f" with recipient {recipient.blood_group.value}",
                      "transfusion_group_incompatible")
            record = validate_transfusion(TransfusionRecord(
                transfusion_id=transfusion_id or f"TXN-{unit_id}", unit_id=unit_id,
                recipient_ref=recipient.recipient_ref, hospital_id=str(issue["hospital_id"]),
                order_id=str(issue["order_id"]), issue_id=str(issue["issue_id"]),
                allocation_id=str(issue["allocation_id"]), transfused_at=at, outcome=outcome,
                volume_ml=volume_ml, recorded_by=recorder, notes=notes))
            if record.volume_ml > unit.volume_ml:
                reject(f"volume {record.volume_ml}ml exceeds unit {unit_id}"
                       f" volume {unit.volume_ml}ml", "volume_exceeds_unit")
            self._require_new("transfusions", record.transfusion_id, "duplicate_transfusion")
            self._insert("transfusions", record)
            self._audit_event(recorder, "transfusion.record", record.transfusion_id,
                              f"{unit_id} to {recipient_ref} at {record.hospital_id}:"
                              f" {outcome.value} {record.volume_ml}ml")
        return record

    def list_transfusions(self, *, recipient_ref: str | None = None,
                          hospital_id: str | None = None,
                          outcome: TransfusionOutcome | None = None, limit: int = 100,
                          offset: int = 0) -> tuple[TransfusionRecord, ...]:
        return self._page("transfusions", {"recipient_ref": recipient_ref,
                                           "hospital_id": hospital_id, "outcome": outcome},
                          "transfused_at, transfusion_id", TransfusionRecord,
                          limit=limit, offset=offset)

    def recipient_history(self, recipient_ref: str) -> tuple[TransfusionRecord, ...]:
        self.get_recipient(recipient_ref)
        return self.list_transfusions(recipient_ref=recipient_ref, limit=1000)

    def unit_trace(self, unit_id: str) -> UnitTrace:
        unit = fetch_unit(self._store, unit_id)
        donation = self._query_one(
            "SELECT donor_id FROM donations WHERE donation_id = ?", (unit.donation_id,))
        siblings = self._query(
            "SELECT unit_id FROM component_units WHERE donation_id = ? ORDER BY unit_id",
            (unit.donation_id,)) if unit.donation_id else []
        issue = self._latest_issue(unit_id)
        allocation = issue or self._query_one(
            "SELECT a.allocation_id, a.order_id, o.hospital_id FROM allocations a"
            " JOIN hospital_orders o ON o.order_id = a.order_id WHERE a.unit_id = ?"
            " ORDER BY a.allocated_at DESC, a.allocation_id DESC LIMIT 1", (unit_id,))
        transfusion_row = self._query_one(
            "SELECT * FROM transfusions WHERE unit_id = ?", (unit_id,))
        transfusion = (from_row(TransfusionRecord, transfusion_row)
                       if transfusion_row is not None else None)
        return UnitTrace(
            unit_id=unit.unit_id, donation_id=unit.donation_id,
            donor_id=_text_or_none(donation, "donor_id"), component_type=unit.component_type,
            blood_group=unit.blood_group, status=unit.status,
            parent_unit_id=unit.parent_unit_id,
            donation_components=tuple(str(row["unit_id"]) for row in siblings) or (unit_id,),
            allocation_id=_text_or_none(allocation, "allocation_id"),
            order_id=_text_or_none(allocation, "order_id"),
            hospital_id=_text_or_none(allocation, "hospital_id"),
            issue_id=_text_or_none(issue, "issue_id"),
            issued_at=_moment_or_none(issue, "issued_at"),
            recipient_ref=transfusion.recipient_ref if transfusion else None,
            transfusion_id=transfusion.transfusion_id if transfusion else None,
            transfused_at=transfusion.transfused_at if transfusion else None,
            outcome=transfusion.outcome if transfusion else None)

    def donor_trace(self, donor_id: str, *, limit: int = 1000) -> DonorTrace:
        if not self._exists("SELECT 1 FROM donors WHERE donor_id = ?", (donor_id,)):
            missing(f"donor_id {donor_id} not found", "donor_not_found")
        rows = self._query(
            "SELECT d.donation_id, u.unit_id, u.component_type, u.blood_group, u.status,"
            " t.hospital_id, t.recipient_ref, t.transfused_at, t.outcome FROM donations d"
            " JOIN component_units u ON u.donation_id = d.donation_id"
            " LEFT JOIN transfusions t ON t.unit_id = u.unit_id WHERE d.donor_id = ?"
            " ORDER BY d.collected_at, u.unit_id LIMIT ?", (donor_id, validate_page(limit, 0)[0]))
        entries = tuple(DonorTraceEntry(
            donation_id=str(row["donation_id"]), unit_id=str(row["unit_id"]),
            component_type=ComponentType.parse(str(row["component_type"])),
            blood_group=BloodGroup.parse(str(row["blood_group"])),
            status=ComponentStatus.parse(str(row["status"])),
            hospital_id=_text_or_none(row, "hospital_id"),
            recipient_ref=_text_or_none(row, "recipient_ref"),
            transfused_at=_moment_or_none(row, "transfused_at"),
            outcome=(TransfusionOutcome.parse(str(row["outcome"]))
                     if row["outcome"] is not None else None)) for row in rows)
        return DonorTrace(donor_id=donor_id, entries=entries)
