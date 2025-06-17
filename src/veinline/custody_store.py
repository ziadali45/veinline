"""Persistence for laboratory sample chain of custody.

Every mutation is one transaction with its audit row, actor required.
A handover whose ``from_holder`` is not the holder the chain expects
is recorded, not refused: the gap is a fact the timeline must show,
and refusing it would lose the very evidence an investigation needs.
What is refused is impossible state -- a second open transfer, a
receipt for a transfer already received, an aliquot from a sample
that was never accepted, disposal before retention expires.
Acceptance decisions are stored on the sample with their reason
codes; gaps are derived from the transfer chain on every read, so
they cannot disagree with the domain rules.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from veinline.custody import (
    AcceptanceDecision,
    Container,
    CustodyGap,
    CustodyTransfer,
    LabSample,
    SampleCondition,
    SampleStatus,
    assess_acceptance,
    current_holder,
    derive_aliquot,
    detect_gaps,
    disposal_due,
    retention_deadline,
    validate_disposal,
    validate_sample,
    validate_transfer,
)
from veinline.failures import block, reject
from veinline.lab_qc import decimal_text
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import format_datetime
from veinline.validation import validate_page


@dataclass(frozen=True)
class AcceptanceOutcome:
    """A decided sample with the exact decision behind it."""

    sample: LabSample
    decision: AcceptanceDecision


@dataclass(frozen=True)
class SampleTimeline:
    """One sample's whole chain: transfers, aliquots, gaps, holder."""

    sample: LabSample
    transfers: tuple[CustodyTransfer, ...]
    aliquots: tuple[LabSample, ...]
    gaps: tuple[CustodyGap, ...]
    holder: str


class CustodyStore(Repository):
    """Lab samples, their transfers, decisions, and disposal."""

    def register_sample(self, sample: LabSample, *, actor: str) -> LabSample:
        checked = validate_sample(sample)
        if checked.status is not SampleStatus.REGISTERED or checked.parent_sample_id:
            block("a registered sample starts undecided and parentless; "
                  "aliquots are derived from their parent", "sample_must_start_registered")
        with self._write(actor, checked.collected_at) as registrar:
            self._require_new("lab_samples", checked.sample_id, "duplicate_sample")
            self._insert("lab_samples", checked, volume_ml=decimal_text(checked.volume_ml))
            detail = (f"{checked.sample_type.value} from {checked.source_ref}"
                      f" {decimal_text(checked.volume_ml)}ml {checked.container.value}")
            self._audit_event(registrar, "custody.register", checked.sample_id, detail)
        return self.get_sample(checked.sample_id)

    def get_sample(self, sample_id: str) -> LabSample:
        return self._get("lab_samples", sample_id, "sample_not_found", LabSample)

    def list_samples(self, *, status: SampleStatus | None = None,
                     source_ref: str | None = None, parent_sample_id: str | None = None,
                     limit: int = 100, offset: int = 0) -> tuple[LabSample, ...]:
        filters: dict[str, object] = {"status": status, "source_ref": source_ref,
                                      "parent_sample_id": parent_sample_id}
        return self._page("lab_samples", filters, "collected_at, sample_id",
                          LabSample, limit=limit, offset=offset)

    def dispatch(self, transfer: CustodyTransfer, *, actor: str) -> CustodyTransfer:
        """Record a handover leaving ``from_holder``; receipt comes later."""
        checked = validate_transfer(transfer)
        if not checked.is_open:
            block("a transfer starts open; record its receipt separately",
                  "transfer_must_start_open")
        with self._write(actor, checked.dispatched_at) as dispatcher:
            sample = self.get_sample(checked.sample_id)
            if sample.status is SampleStatus.DISPOSED:
                block(f"sample {sample.sample_id} is disposed", "sample_disposed")
            if checked.dispatched_at < sample.collected_at:
                reject("a sample cannot be dispatched before it was collected",
                       "dispatched_before_collected")
            if any(entry.is_open for entry in self.list_transfers(checked.sample_id)):
                block(f"sample {checked.sample_id} already has an open transfer",
                      "open_transfer_exists")
            self._require_new("lab_sample_transfers", checked.transfer_id,
                              "duplicate_transfer")
            self._insert("lab_sample_transfers", checked)
            detail = f"{checked.sample_id} {checked.from_holder} -> {checked.to_holder}"
            self._audit_event(dispatcher, "custody.dispatch", checked.transfer_id, detail)
        return self.get_transfer(checked.transfer_id)

    def get_transfer(self, transfer_id: str) -> CustodyTransfer:
        return self._get("lab_sample_transfers", transfer_id, "transfer_not_found",
                         CustodyTransfer)

    def list_transfers(self, sample_id: str, *, limit: int = 100,
                       offset: int = 0) -> tuple[CustodyTransfer, ...]:
        self.get_sample(sample_id)
        return self._page("lab_sample_transfers", {"sample_id": sample_id},
                          "dispatched_at, transfer_id", CustodyTransfer,
                          limit=limit, offset=offset)

    def receive(self, transfer_id: str, *, received_at: datetime,
                condition: SampleCondition | None = None,
                temperature_celsius: Decimal | None = None,
                actor: str) -> CustodyTransfer:
        """Close an open transfer with its receipt condition/temperature."""
        seen = condition or SampleCondition()
        with self._write(actor, received_at) as receiver:
            current = self.get_transfer(transfer_id)
            if not current.is_open:
                block(f"transfer {transfer_id} was already received",
                      "transfer_already_received")
            checked = validate_transfer(replace(
                current, received_at=received_at, haemolysed=seen.haemolysed,
                clotted=seen.clotted, mislabelled=seen.mislabelled,
                temperature_celsius=temperature_celsius))
            self._update("lab_sample_transfers", transfer_id, {
                "received_at": format_datetime(received_at),
                "haemolysed": int(seen.haemolysed),
                "clotted": int(seen.clotted),
                "mislabelled": int(seen.mislabelled),
                "temperature_celsius": (decimal_text(temperature_celsius)
                                        if temperature_celsius is not None else None)})
            flags = [name for name, seen in (("haemolysed", seen.haemolysed),
                                             ("clotted", seen.clotted),
                                             ("mislabelled", seen.mislabelled)) if seen]
            detail = f"{checked.sample_id} received by {checked.to_holder}"
            detail += f" {','.join(flags)}" if flags else " clean"
            if temperature_celsius is not None:
                detail += f" {decimal_text(temperature_celsius)}C"
            self._audit_event(receiver, "custody.receive", transfer_id, detail)
        return self.get_transfer(transfer_id)

    def decide(self, sample_id: str, *, condition: SampleCondition | None = None,
               temperature_celsius: Decimal | None = None, actor: str,
               at: datetime) -> AcceptanceOutcome:
        """Accept or reject a registered sample against its criteria.

        Condition flags merge with the latest receipt's (a clot seen
        on receipt is still seen at the bench), and the receipt
        temperature stands unless the bench measured its own.
        """
        seen = condition or SampleCondition()
        with self._write(actor, at) as decider:
            sample = self.get_sample(sample_id)
            if sample.status is not SampleStatus.REGISTERED:
                block(f"sample {sample_id} is already {sample.status.value}",
                      "sample_already_decided")
            received = [entry for entry in self.list_transfers(sample_id, limit=1000)
                        if not entry.is_open]
            latest = received[-1] if received else None
            merged = SampleCondition(
                seen.haemolysed or bool(latest and latest.haemolysed),
                seen.clotted or bool(latest and latest.clotted),
                seen.mislabelled or bool(latest and latest.mislabelled))
            temperature = temperature_celsius
            if temperature is None and latest is not None:
                temperature = latest.temperature_celsius
            decision = assess_acceptance(sample, merged, decided_at=at,
                                         temperature_celsius=temperature)
            status = SampleStatus.ACCEPTED if decision.accepted else SampleStatus.REJECTED
            retain_until = retention_deadline(sample, decided_at=at,
                                              accepted=decision.accepted)
            self._update("lab_samples", sample_id, {
                "status": status.value, "decided_at": format_datetime(at),
                "decided_by": decider,
                "rejection_reasons": _reasons_json(decision.reason_codes),
                "retain_until": format_datetime(retain_until)})
            detail = (f"{sample.sample_type.value} transit {decision.transit_minutes}min"
                      + ("" if decision.accepted
                         else f" {','.join(decision.reason_codes)}"))
            action = "custody.accept" if decision.accepted else "custody.reject"
            self._audit_event(decider, action, sample_id, detail)
        return AcceptanceOutcome(self.get_sample(sample_id), decision)

    def derive_aliquot(self, parent_id: str, aliquot_id: str, volume_ml: Decimal,
                       container: Container, *, actor: str,
                       at: datetime) -> LabSample:
        """Derive an aliquot; sibling volumes share the parent's volume."""
        with self._write(actor, at) as deriver:
            parent = self.get_sample(parent_id)
            child = derive_aliquot(parent, aliquot_id, volume_ml, container,
                                   derived_at=at, derived_by=deriver)
            siblings = self.list_samples(parent_sample_id=parent_id, limit=1000)
            taken = sum((entry.volume_ml for entry in siblings), Decimal(0))
            if taken + child.volume_ml > parent.volume_ml:
                reject(f"aliquots of {parent_id} would take {taken + child.volume_ml}ml"
                       f" of {parent.volume_ml}ml", "aliquot_exceeds_parent_remaining")
            self._require_new("lab_samples", child.sample_id, "duplicate_sample")
            self._insert("lab_samples", child, volume_ml=decimal_text(child.volume_ml))
            detail = f"from {parent_id} {decimal_text(child.volume_ml)}ml {container.value}"
            self._audit_event(deriver, "custody.aliquot", child.sample_id, detail)
        return self.get_sample(child.sample_id)

    def dispose(self, sample_id: str, *, method: str, actor: str,
                at: datetime) -> LabSample:
        """Dispose of a decided sample once retention has expired."""
        with self._write(actor, at) as disposer:
            sample = self.get_sample(sample_id)
            cleaned = validate_disposal(sample, disposed_at=at, method=method)
            self._update("lab_samples", sample_id, {
                "status": SampleStatus.DISPOSED.value,
                "disposed_at": format_datetime(at), "disposed_by": disposer,
                "disposal_method": cleaned})
            self._audit_event(disposer, "custody.dispose", sample_id, cleaned)
        return self.get_sample(sample_id)

    def list_rejected(self, *, limit: int = 100,
                      offset: int = 0) -> tuple[LabSample, ...]:
        return self.list_samples(status=SampleStatus.REJECTED, limit=limit, offset=offset)

    def retention_due(self, as_of: datetime, *, limit: int = 100,
                      offset: int = 0) -> tuple[LabSample, ...]:
        """Decided samples whose retention deadline has passed."""
        validate_page(limit, offset)
        rows = self._query(
            "SELECT * FROM lab_samples WHERE status IN ('accepted', 'rejected')"
            " AND retain_until IS NOT NULL AND retain_until <= ?"
            " ORDER BY retain_until, sample_id LIMIT ? OFFSET ?",
            (format_datetime(as_of), limit, offset))
        due = tuple(from_row(LabSample, row) for row in rows)
        return tuple(sample for sample in due if disposal_due(sample, as_of))

    def timeline(self, sample_id: str, *,
                 as_of: datetime | None = None) -> SampleTimeline:
        sample = self.get_sample(sample_id)
        transfers = self.list_transfers(sample_id, limit=1000)
        aliquots = self.list_samples(parent_sample_id=sample_id, limit=1000)
        return SampleTimeline(sample, transfers, aliquots,
                              detect_gaps(sample, transfers, as_of=as_of),
                              current_holder(sample, transfers))


def _reasons_json(reason_codes: tuple[str, ...]) -> str:
    return json.dumps(list(reason_codes))
