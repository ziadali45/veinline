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

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from veinline.custody import (
    CustodyTransfer,
    LabSample,
    SampleCondition,
    SampleStatus,
    validate_sample,
    validate_transfer,
)
from veinline.failures import block, reject
from veinline.lab_qc import decimal_text
from veinline.repository import Repository
from veinline.timeutil import format_datetime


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
