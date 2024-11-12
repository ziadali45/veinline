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
from dataclasses import replace
from datetime import datetime

from veinline.blood import BloodGroup, compatible
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.failures import block, reject
from veinline.recipients import (
    Recipient,
    TransfusionOutcome,
    TransfusionRecord,
    validate_recipient,
    validate_transfusion,
)
from veinline.repository import Repository
from veinline.timeutil import stored_datetime, utc_now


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
