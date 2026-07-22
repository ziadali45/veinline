"""Custody transfers, gap detection, and sample retention.

Sample specs and acceptance live in veinline.custody_sample and
are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from veinline.custody_sample import (
    MAX_PLAUSIBLE_CELSIUS,
    MAX_SAMPLE_VOLUME_ML,
    MIN_PLAUSIBLE_CELSIUS,
    SAMPLE_SPECS,
    AcceptanceDecision,
    Container,
    LabSample,
    SampleCondition,
    SampleSpec,
    SampleStatus,
    SampleType,
    assess_acceptance,
    exact_minutes,
    require_temperature_celsius,
    require_volume_ml,
    validate_sample,
)
from veinline.failures import block, reject
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import cleaned_record, require_identifier, require_text

__all__ = [
    "MAX_PLAUSIBLE_CELSIUS",
    "MAX_SAMPLE_VOLUME_ML",
    "MIN_PLAUSIBLE_CELSIUS",
    "REJECTED_RETENTION",
    "SAMPLE_SPECS",
    "AcceptanceDecision",
    "Container",
    "CustodyGap",
    "CustodyTransfer",
    "LabSample",
    "SampleCondition",
    "SampleSpec",
    "SampleStatus",
    "SampleType",
    "assess_acceptance",
    "current_holder",
    "derive_aliquot",
    "detect_gaps",
    "disposal_due",
    "exact_minutes",
    "require_temperature_celsius",
    "require_volume_ml",
    "retention_deadline",
    "validate_disposal",
    "validate_sample",
    "validate_transfer",
]

# Rejected samples are kept briefly for the rejection to be queried,
# then disposed of; accepted samples follow their type's retention.
REJECTED_RETENTION = timedelta(hours=24)

@dataclass(frozen=True)
class CustodyTransfer(Noted):
    """One handover: dispatched by one holder, received by the next.

    Condition and temperature are receipt facts, so they stay empty
    while the transfer is open (dispatched, not yet received).
    """

    transfer_id: str
    sample_id: str
    from_holder: str
    to_holder: str
    dispatched_at: datetime
    received_at: datetime | None = None
    haemolysed: bool = False
    clotted: bool = False
    mislabelled: bool = False
    temperature_celsius: Decimal | None = None

    @property
    def is_open(self) -> bool:
        return self.received_at is None

    @property
    def condition(self) -> SampleCondition:
        return SampleCondition(self.haemolysed, self.clotted, self.mislabelled)


def validate_transfer(transfer: CustodyTransfer) -> CustodyTransfer:
    """Clean a handover; receipt facts need a receipt to attach to."""
    require_aware(transfer.dispatched_at, message="dispatched_at must carry a timezone")
    from_holder = require_text(transfer.from_holder, "from_holder")
    to_holder = require_text(transfer.to_holder, "to_holder")
    if from_holder == to_holder:
        reject("a custody transfer needs two different holders", "transfer_same_holder")
    if transfer.received_at is None:
        if transfer.condition != SampleCondition() or transfer.temperature_celsius is not None:
            reject("condition and temperature are recorded on receipt",
                   "receipt_facts_without_receipt")
    else:
        require_aware(transfer.received_at, message="received_at must carry a timezone")
        if transfer.received_at < transfer.dispatched_at:
            reject("a sample cannot be received before it was dispatched",
                   "received_before_dispatched")
    temperature = (require_temperature_celsius(transfer.temperature_celsius)
                   if transfer.temperature_celsius is not None else None)
    return cleaned_record(transfer, transfer_id=require_identifier,
                          sample_id=require_identifier, from_holder=from_holder,
                          to_holder=to_holder, temperature_celsius=temperature)


@dataclass(frozen=True)
class CustodyGap:
    """An interval no recorded holder accounts for, exactly measured."""

    start_at: datetime
    end_at: datetime
    minutes: Fraction
    reason: str
    expected_holder: str
    recorded_holder: str


def _gap(start: datetime, end: datetime, reason: str,
         expected: str, recorded: str) -> CustodyGap:
    return CustodyGap(start, end, max(exact_minutes(start, end), Fraction(0)),
                      reason, expected, recorded)


def detect_gaps(sample: LabSample, transfers: tuple[CustodyTransfer, ...], *,
                as_of: datetime | None = None) -> tuple[CustodyGap, ...]:
    """Unaccounted intervals in one sample's holder chain.

    The collector accounts for the sample until the first dispatch,
    each receiver until they dispatch it on. A dispatch by anyone
    else leaves the interval since the last receipt (or collection)
    unaccounted; a dispatch before the previous receipt overlaps two
    holders at once; and a transfer still open past the type's
    transit limit at ``as_of`` is unaccounted from that deadline.
    """
    checked = validate_sample(sample)
    if as_of is not None:
        require_aware(as_of, message="as_of must carry a timezone")
    ordered = sorted((validate_transfer(entry) for entry in transfers),
                     key=lambda entry: (entry.dispatched_at, entry.transfer_id))
    gaps: list[CustodyGap] = []
    expected, accounted_until = checked.collected_by, checked.collected_at
    for transfer in ordered:
        if transfer.sample_id != checked.sample_id:
            reject(f"transfer {transfer.transfer_id} is for another sample",
                   "transfer_sample_mismatch")
        if transfer.dispatched_at < checked.collected_at:
            reject("a sample cannot be dispatched before it was collected",
                   "dispatched_before_collected")
        if transfer.from_holder != expected:
            gaps.append(_gap(accounted_until, transfer.dispatched_at,
                             "unaccounted_holder", expected, transfer.from_holder))
        elif transfer.dispatched_at < accounted_until:
            gaps.append(_gap(transfer.dispatched_at, accounted_until,
                             "overlapping_custody", expected, transfer.from_holder))
        expected = transfer.to_holder
        accounted_until = transfer.received_at or transfer.dispatched_at
        if transfer.is_open and as_of is not None:
            deadline = transfer.dispatched_at + timedelta(
                minutes=checked.spec.max_transit_minutes)
            if as_of > deadline:
                gaps.append(_gap(deadline, as_of, "receipt_overdue",
                                 transfer.to_holder, ""))
    return tuple(gaps)


def current_holder(sample: LabSample, transfers: tuple[CustodyTransfer, ...]) -> str:
    """Who accounts for the sample now: last receiver, else collector."""
    if not transfers:
        return sample.collected_by
    latest = max(transfers, key=lambda entry: (entry.dispatched_at, entry.transfer_id))
    return latest.to_holder


def derive_aliquot(parent: LabSample, aliquot_id: str, volume_ml: Decimal,
                   container: Container, *, derived_at: datetime,
                   derived_by: str) -> LabSample:
    """Derive an aliquot child from an accepted parent sample.

    The child inherits type, source, collection moment, and the
    parent's retention deadline; it starts accepted because the
    parent was, with the derivation as its decision. Cumulative
    volume against the parent is the store's check, against siblings.
    """
    checked = validate_sample(parent)
    if checked.status is not SampleStatus.ACCEPTED:
        block(f"sample {checked.sample_id} is {checked.status.value}; "
              "only an accepted sample yields aliquots", "aliquot_parent_not_accepted")
    require_aware(derived_at, message="derived_at must carry a timezone")
    if derived_at < checked.collected_at:
        reject("an aliquot cannot be derived before collection", "derived_before_collected")
    volume = require_volume_ml(volume_ml)
    if volume > checked.volume_ml:
        reject(f"aliquot volume {volume} exceeds parent volume {checked.volume_ml}",
               "aliquot_exceeds_parent")
    return validate_sample(LabSample(
        aliquot_id, checked.sample_type, checked.source_ref, checked.collected_at,
        require_text(derived_by, "derived_by"), container, volume,
        parent_sample_id=checked.sample_id, status=SampleStatus.ACCEPTED,
        decided_at=derived_at, decided_by=require_text(derived_by, "derived_by"),
        retain_until=checked.retain_until))


def retention_deadline(sample: LabSample, *, decided_at: datetime,
                       accepted: bool) -> datetime:
    """When disposal becomes due after an acceptance decision.

    Accepted samples are retained from collection for the type's
    retention; rejected ones only briefly from the decision, long
    enough for the rejection to be queried with the sender.
    """
    if accepted:
        return sample.collected_at + timedelta(days=sample.spec.retention_days)
    return decided_at + REJECTED_RETENTION


def disposal_due(sample: LabSample, as_of: datetime) -> bool:
    """True once a decided sample's retention deadline has passed."""
    require_aware(as_of, message="as_of must carry a timezone")
    return (sample.status in (SampleStatus.ACCEPTED, SampleStatus.REJECTED)
            and sample.retain_until is not None and as_of >= sample.retain_until)


def validate_disposal(sample: LabSample, *, disposed_at: datetime, method: str) -> str:
    """Refuse disposal before retention expires; return clean method."""
    require_aware(disposed_at, message="disposed_at must carry a timezone")
    if sample.status not in (SampleStatus.ACCEPTED, SampleStatus.REJECTED):
        block(f"sample {sample.sample_id} is {sample.status.value}; "
              "only a decided sample can be disposed of", "sample_not_disposable")
    if sample.retain_until is None or disposed_at < sample.retain_until:
        block(f"sample {sample.sample_id} is retained until {sample.retain_until}",
              "retention_not_expired")
    return require_text(method, "disposal_method")
