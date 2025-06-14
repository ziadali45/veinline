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

from veinline.failures import reject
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
