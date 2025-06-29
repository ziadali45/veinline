"""Laboratory sample chain of custody: registration and acceptance.

A sample is registered once, against an opaque source reference (a
donation, patient, or request identifier -- never a name), with its
container and exact volume. Acceptance is judged against the sample
type's own criteria in ``SAMPLE_SPECS``: required container, minimum
volume, longest collection-to-receipt transit, and temperature band.
Haemolysis and clotting only reject the types they actually spoil --
serum is expected to clot, a haemolysed cord sample still groups.
Volumes/temperatures are exact ``Decimal`` values and derived
durations/shortfalls exact ``Fraction`` values, so a sample exactly
on a bound is decided by arithmetic: bounds are inclusive.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from veinline.failures import block, reject
from veinline.lab_qc import require_qc_decimal
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_text

# A sample tube holds millilitres, not litres; the cap catches a
# volume keyed in the wrong unit before it reaches acceptance maths.
MAX_SAMPLE_VOLUME_ML = Decimal("50")
MIN_PLAUSIBLE_CELSIUS = Decimal("-80")
MAX_PLAUSIBLE_CELSIUS = Decimal("40")
# Rejected samples are kept briefly for the rejection to be queried,
# then disposed of; accepted samples follow their type's retention.
REJECTED_RETENTION = timedelta(hours=24)


class SampleType(ParseableEnum):
    EDTA_WHOLE_BLOOD = "edta_whole_blood"
    CITRATE_PLASMA = "citrate_plasma"
    SERUM = "serum"
    HEPARIN_PLASMA = "heparin_plasma"
    CORD_BLOOD = "cord_blood"


class Container(ParseableEnum):
    EDTA_TUBE = "edta_tube"
    CITRATE_TUBE = "citrate_tube"
    SERUM_TUBE = "serum_tube"
    HEPARIN_TUBE = "heparin_tube"
    PLAIN_BOTTLE = "plain_bottle"


class SampleStatus(ParseableEnum):
    REGISTERED = "registered"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    DISPOSED = "disposed"


@dataclass(frozen=True)
class SampleSpec:
    """Acceptance and retention criteria for one sample type."""

    container: Container
    minimum_volume_ml: Decimal
    max_transit_minutes: int
    retention_days: int
    temperature_min_celsius: Decimal
    temperature_max_celsius: Decimal
    haemolysis_rejects: bool
    clot_rejects: bool


def _spec(container: Container, minimum: str, transit_minutes: int, retention_days: int,
          *, low: str, high: str, haemolysis: bool, clot: bool) -> SampleSpec:
    return SampleSpec(container, Decimal(minimum), transit_minutes, retention_days,
                      Decimal(low), Decimal(high), haemolysis, clot)


# Service policy per type: citrate coagulation samples travel at room
# temperature and spoil within hours, EDTA grouping samples keep for
# days refrigerated, and only anticoagulated types reject for clots.
SAMPLE_SPECS: dict[SampleType, SampleSpec] = {
    SampleType.EDTA_WHOLE_BLOOD: _spec(Container.EDTA_TUBE, "3", 4320, 7, low="2", high="8",
                                       haemolysis=True, clot=True),
    SampleType.CITRATE_PLASMA: _spec(Container.CITRATE_TUBE, "1.8", 240, 2, low="18", high="25",
                                     haemolysis=True, clot=True),
    SampleType.SERUM: _spec(Container.SERUM_TUBE, "2", 1440, 7, low="2", high="8",
                            haemolysis=True, clot=False),
    SampleType.HEPARIN_PLASMA: _spec(Container.HEPARIN_TUBE, "2", 480, 3, low="2", high="8",
                                     haemolysis=True, clot=True),
    SampleType.CORD_BLOOD: _spec(Container.EDTA_TUBE, "1", 2880, 7, low="2", high="8",
                                 haemolysis=False, clot=True),
}


@dataclass(frozen=True)
class LabSample:
    """One registered sample; an aliquot names its parent sample.

    Decision, retention, and disposal fields start empty:
    registration alone decides nothing.
    """

    sample_id: str
    sample_type: SampleType
    source_ref: str
    collected_at: datetime
    collected_by: str
    container: Container
    volume_ml: Decimal
    parent_sample_id: str | None = None
    status: SampleStatus = SampleStatus.REGISTERED
    decided_at: datetime | None = None
    decided_by: str = ""
    rejection_reasons: tuple[str, ...] = ()
    retain_until: datetime | None = None
    disposed_at: datetime | None = None
    disposed_by: str = ""
    disposal_method: str = ""
    notes: str = ""

    @property
    def spec(self) -> SampleSpec:
        return SAMPLE_SPECS[self.sample_type]

    @property
    def is_aliquot(self) -> bool:
        return self.parent_sample_id is not None


def require_volume_ml(volume_ml: Decimal) -> Decimal:
    """Exact sample volume in millilitres, plausible for one tube."""
    checked = require_qc_decimal(volume_ml, "volume_ml")
    if not Decimal(0) < checked <= MAX_SAMPLE_VOLUME_ML:
        reject(f"volume_ml {checked} is outside 0..{MAX_SAMPLE_VOLUME_ML}",
               "volume_ml_out_of_range")
    return checked


def require_temperature_celsius(temperature: Decimal) -> Decimal:
    """Exact receipt temperature, plausible for a transported sample."""
    checked = require_qc_decimal(temperature, "temperature_celsius")
    if not MIN_PLAUSIBLE_CELSIUS <= checked <= MAX_PLAUSIBLE_CELSIUS:
        reject(f"temperature_celsius {checked} is outside "
               f"{MIN_PLAUSIBLE_CELSIUS}..{MAX_PLAUSIBLE_CELSIUS}",
               "temperature_celsius_out_of_range")
    return checked


def validate_sample(sample: LabSample) -> LabSample:
    """Clean a registration; acceptance criteria are judged separately.

    A haemolysed, short, or wrongly-containered sample still
    registers -- the rejection is a recorded decision on a real
    sample, not a reason to pretend it never arrived.
    """
    require_aware(sample.collected_at, message="collected_at must carry a timezone")
    parent = (require_identifier(sample.parent_sample_id, "parent_sample_id")
              if sample.parent_sample_id is not None else None)
    sample_id = require_identifier(sample.sample_id, "sample_id")
    if parent == sample_id:
        reject("a sample cannot be its own parent aliquot", "sample_parent_is_self")
    return replace(sample, sample_id=sample_id,
                   source_ref=require_identifier(sample.source_ref, "source_ref"),
                   collected_by=require_text(sample.collected_by, "collected_by"),
                   volume_ml=require_volume_ml(sample.volume_ml),
                   parent_sample_id=parent, notes=sample.notes.strip())


@dataclass(frozen=True)
class SampleCondition:
    """What the receiving bench sees when the sample is opened."""

    haemolysed: bool = False
    clotted: bool = False
    mislabelled: bool = False

    @property
    def flag_names(self) -> tuple[str, ...]:
        """Names of the flags actually seen, in criteria order."""
        return tuple(name for name in ("haemolysed", "clotted", "mislabelled")
                     if getattr(self, name))


@dataclass(frozen=True)
class AcceptanceDecision:
    """The acceptance verdict with the exact figures behind it."""

    sample_id: str
    accepted: bool
    reason_codes: tuple[str, ...]
    decided_at: datetime
    transit_minutes: Fraction
    transit_deadline: datetime
    volume_shortfall_ml: Fraction | None
    temperature_deviation_celsius: Fraction | None


def exact_minutes(start: datetime, end: datetime) -> Fraction:
    """Exact minutes from ``start`` to ``end``; negative if reversed."""
    delta = end - start
    seconds = delta.days * 86400 + delta.seconds
    return Fraction(seconds, 60) + Fraction(delta.microseconds, 60_000_000)


def assess_acceptance(sample: LabSample, condition: SampleCondition, *,
                      decided_at: datetime,
                      temperature_celsius: Decimal | None = None) -> AcceptanceDecision:
    """Judge ``sample`` against its type's criteria at receipt.

    Every failing criterion is named, in a fixed order, so a sample
    rejected for three reasons says all three. A decision before
    collection is unusable input, not a rejection.
    """
    checked = validate_sample(sample)
    require_aware(decided_at, message="decided_at must carry a timezone")
    if decided_at < checked.collected_at:
        reject("a sample cannot be decided before it was collected",
               "decided_before_collected")
    spec = checked.spec
    reasons: list[str] = []
    if condition.mislabelled:
        reasons.append("mislabelled")
    if checked.container is not spec.container:
        reasons.append("wrong_container")
    if condition.haemolysed and spec.haemolysis_rejects:
        reasons.append("haemolysed")
    if condition.clotted and spec.clot_rejects:
        reasons.append("clotted")
    shortfall = Fraction(spec.minimum_volume_ml) - Fraction(checked.volume_ml)
    if shortfall > 0:
        reasons.append("insufficient_volume")
    transit = exact_minutes(checked.collected_at, decided_at)
    if transit > spec.max_transit_minutes:
        reasons.append("expired_transit_time")
    deviation = _temperature_deviation(spec, temperature_celsius)
    if deviation is not None and deviation > 0:
        reasons.append("temperature_out_of_range")
    return AcceptanceDecision(
        checked.sample_id, not reasons, tuple(reasons), decided_at, transit,
        checked.collected_at + timedelta(minutes=spec.max_transit_minutes),
        shortfall if shortfall > 0 else None, deviation)


def _temperature_deviation(spec: SampleSpec,
                           temperature: Decimal | None) -> Fraction | None:
    """Exact degrees outside the type's band; None if unmeasured."""
    if temperature is None:
        return None
    checked = Fraction(require_temperature_celsius(temperature))
    return max(Fraction(spec.temperature_min_celsius) - checked,
               checked - Fraction(spec.temperature_max_celsius), Fraction(0))


@dataclass(frozen=True)
class CustodyTransfer:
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
    notes: str = ""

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
    return replace(transfer,
                   transfer_id=require_identifier(transfer.transfer_id, "transfer_id"),
                   sample_id=require_identifier(transfer.sample_id, "sample_id"),
                   from_holder=from_holder, to_holder=to_holder,
                   temperature_celsius=temperature, notes=transfer.notes.strip())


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
