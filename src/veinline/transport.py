"""Shipment lifecycle, transport temperature assessment, and unit returns.

Temperature bands come from ``COMPONENT_SPECS`` and their bounds are
inclusive: a reading exactly on a bound is in band, matching how the
storage limits themselves are stated. Excursion duration uses a
step-hold assumption -- a reading is taken to hold until the next one
-- because logger samples say nothing about the temperature between
samples, and interpolating would invent precision the record does not
have. The final reading therefore contributes no duration.

An empty observation set is not an excursion: this module reports the
absence of readings and leaves it to the caller to decide whether
missing temperature logging blocks delivery, since that is a service
policy decision rather than a measurement.

Returns are assessed, not raised: a unit that cannot re-enter stock
is an ordinary clinical outcome, so ``assess_return`` returns a
decision with a stable reason code. Only malformed input raises --
naive datetimes, and NaN temperature extremes, which are a broken
record rather than a clinical fact.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from itertools import pairwise

from veinline.blood import COMPONENT_SPECS, ComponentSpec, ComponentType
from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import parse_enum

# Wider than every component band, so genuine excursions are recorded
# rather than refused, while sensor garbage (including a Fahrenheit
# value filed as Celsius) is caught before it reaches an assessment.
MIN_PLAUSIBLE_CELSIUS = -60.0
MAX_PLAUSIBLE_CELSIUS = 60.0


class ShipmentStatus(Enum):
    PACKED = "packed"
    IN_TRANSIT = "in_transit"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"

    @classmethod
    def parse(cls, text: str) -> ShipmentStatus:
        return parse_enum(cls, text, field="shipment_status")


# Delivered and cancelled are terminal: a delivered shipment's history
# is closed, and a cancelled one is never resurrected under the same
# identity. A packed shipment may be cancelled before dispatch, but
# once in transit it can only be delivered -- recalling it is a return
# of its units, not a shipment status change.
_SHIPMENT_TRANSITIONS: dict[ShipmentStatus, frozenset[ShipmentStatus]] = {
    ShipmentStatus.PACKED: frozenset({ShipmentStatus.IN_TRANSIT, ShipmentStatus.CANCELLED}),
    ShipmentStatus.IN_TRANSIT: frozenset({ShipmentStatus.DELIVERED}),
    ShipmentStatus.DELIVERED: frozenset(),
    ShipmentStatus.CANCELLED: frozenset(),
}


def shipment_transition_refusal(current: ShipmentStatus, target: ShipmentStatus) -> str | None:
    """Stable refusal code for a status change, or None when allowed."""
    if target is current:
        return "shipment_status_unchanged"
    if target not in _SHIPMENT_TRANSITIONS[current]:
        return "shipment_transition_forbidden"
    return None


@dataclass(frozen=True)
class TemperatureObservation:
    observed_at: datetime
    celsius: float

    def __post_init__(self) -> None:
        require_aware(self.observed_at)
        # NaN fails every range comparison, so refuse it explicitly
        # before the plausible-range check below.
        if math.isnan(self.celsius):
            reject("temperature reading is not numeric", "temperature_not_numeric")
        if not MIN_PLAUSIBLE_CELSIUS <= self.celsius <= MAX_PLAUSIBLE_CELSIUS:
            reject(
                f"temperature {self.celsius} C outside plausible range "
                f"{MIN_PLAUSIBLE_CELSIUS}..{MAX_PLAUSIBLE_CELSIUS}",
                "temperature_out_of_range",
            )


@dataclass(frozen=True)
class TransportAssessment:
    component_type: ComponentType
    readings: int
    minimum_celsius: float | None
    maximum_celsius: float | None
    excursion: bool
    worst_deviation_celsius: float
    minutes_outside_band: float


def _deviation(celsius: float, band_min: float, band_max: float) -> float:
    """Distance outside the band; zero anywhere inside it, bounds included."""
    return max(band_min - celsius, celsius - band_max, 0.0)


def assess_transport(
    component: ComponentType, observations: tuple[TemperatureObservation, ...]
) -> TransportAssessment:
    """Summarise logger readings against the component's storage band.

    Readings may arrive in any order and are sorted by instant; two
    readings at the same instant are refused, since step-hold duration
    would otherwise depend on which of them happened to sort first.
    """
    spec = COMPONENT_SPECS[component]
    band_min, band_max = spec.storage_min_celsius, spec.storage_max_celsius
    ordered = sorted(observations, key=lambda reading: reading.observed_at)
    for earlier, later in pairwise(ordered):
        if earlier.observed_at == later.observed_at:
            reject(
                f"two temperature readings at {earlier.observed_at.isoformat()}",
                "duplicate_temperature_observation",
            )
    if not ordered:
        return TransportAssessment(component, 0, None, None, False, 0.0, 0.0)
    deviations = [_deviation(reading.celsius, band_min, band_max) for reading in ordered]
    minutes_outside = sum(
        (later.observed_at - earlier.observed_at).total_seconds() / 60.0
        for (earlier, later), deviation in zip(pairwise(ordered), deviations, strict=False)
        if deviation > 0.0
    )
    values = [reading.celsius for reading in ordered]
    return TransportAssessment(
        component_type=component,
        readings=len(ordered),
        minimum_celsius=min(values),
        maximum_celsius=max(values),
        excursion=any(deviation > 0.0 for deviation in deviations),
        worst_deviation_celsius=max(deviations),
        minutes_outside_band=minutes_outside,
    )


# How long a unit may be away from controlled storage and still
# re-enter stock. Frozen components and platelets get the shorter
# window: their bands are the hardest to hold outside a freezer or
# incubator, so a long absence is not trusted even with a logger trace.
RETURN_WINDOW_HOURS: dict[ComponentType, int] = {
    ComponentType.WHOLE_BLOOD: 72,
    ComponentType.RED_CELLS: 72,
    ComponentType.PLASMA: 24,
    ComponentType.PLATELETS: 24,
    ComponentType.CRYOPRECIPITATE: 24,
}

# A returned unit must still have strictly more than this much shelf
# life, so re-entering stock never creates a unit that expires before
# it can realistically be re-issued.
MIN_REMAINING_SHELF_HOURS = 24


@dataclass(frozen=True)
class ReturnFacts:
    component_type: ComponentType
    issued_at: datetime
    returned_at: datetime
    unit_expires_at: datetime
    seal_intact: bool
    # Observed extremes while away; None means not recorded, which is
    # itself grounds for refusal rather than assumed compliance.
    minimum_celsius: float | None
    maximum_celsius: float | None


@dataclass(frozen=True)
class ReturnDecision:
    reenter_stock: bool
    reason_code: str
    detail: str


def _refuse_return(reason_code: str, detail: str) -> ReturnDecision:
    return ReturnDecision(reenter_stock=False, reason_code=reason_code, detail=detail)


def _hours_between(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 3600.0


def _temperature_evidence_refusal(
    facts: ReturnFacts, away_hours: float, spec: ComponentSpec, band: str
) -> ReturnDecision | None:
    """Refusal for missing or out-of-band extremes, or None when sound.

    Both extremes must sit inside the band; checking each extreme
    rather than only the nearer bound also catches an inverted pair
    whose minimum lies above the band.
    """
    if facts.minimum_celsius is None or facts.maximum_celsius is None:
        return _refuse_return(
            "temperature_not_recorded",
            f"no complete temperature record for {away_hours:.1f}h away "
            f"(band {band}); compliance cannot be shown",
        )
    extremes = (facts.minimum_celsius, facts.maximum_celsius)
    if any(math.isnan(extreme) for extreme in extremes):
        reject("temperature extreme is not numeric", "temperature_not_numeric")
    if any(
        _deviation(extreme, spec.storage_min_celsius, spec.storage_max_celsius) > 0.0
        for extreme in extremes
    ):
        return _refuse_return(
            "temperature_excursion",
            f"observed {facts.minimum_celsius}..{facts.maximum_celsius} C while away, "
            f"outside the {band} band for {facts.component_type.value}",
        )
    return None


def assess_return(facts: ReturnFacts) -> ReturnDecision:
    """Decide whether a returned unit may re-enter stock.

    Checks run in a fixed order so the reported reason is the first
    disqualifying fact in a stable sequence: chronology, seal,
    temperature evidence, time away, then remaining shelf life. The
    window deadline itself is acceptable; the shelf-life minimum is
    not -- strictly more than ``MIN_REMAINING_SHELF_HOURS`` must
    remain. NaN extremes raise ``temperature_not_numeric`` instead of
    producing a decision, once the earlier clinical checks have had
    their say.
    """
    for moment in (facts.issued_at, facts.returned_at, facts.unit_expires_at):
        require_aware(moment)
    component = facts.component_type
    spec = COMPONENT_SPECS[component]
    band = f"{spec.storage_min_celsius}..{spec.storage_max_celsius} C"
    away_hours = _hours_between(facts.issued_at, facts.returned_at)
    if facts.returned_at < facts.issued_at:
        return _refuse_return(
            "return_before_issue",
            f"returned {-away_hours:.1f}h before it was issued",
        )
    if not facts.seal_intact:
        return _refuse_return(
            "seal_broken",
            f"seal not intact after {away_hours:.1f}h away; unit cannot re-enter stock",
        )
    temperature_refusal = _temperature_evidence_refusal(facts, away_hours, spec, band)
    if temperature_refusal is not None:
        return temperature_refusal
    window_hours = RETURN_WINDOW_HOURS[component]
    deadline = facts.issued_at + timedelta(hours=window_hours)
    if facts.returned_at > deadline:
        return _refuse_return(
            "return_window_exceeded",
            f"returned {away_hours:.1f}h after issue, beyond the {window_hours}h "
            f"window for {component.value}",
        )
    shelf_hours = _hours_between(facts.returned_at, facts.unit_expires_at)
    if facts.unit_expires_at <= facts.returned_at + timedelta(hours=MIN_REMAINING_SHELF_HOURS):
        return _refuse_return(
            "insufficient_shelf_life",
            f"only {shelf_hours:.1f}h of shelf life remains; more than "
            f"{MIN_REMAINING_SHELF_HOURS}h is required to re-enter stock",
        )
    return ReturnDecision(
        reenter_stock=True,
        reason_code="return_accepted",
        detail=(
            f"returned {away_hours:.1f}h after issue within the {window_hours}h window, "
            f"seal intact, observed {facts.minimum_celsius}..{facts.maximum_celsius} C "
            f"within the {band} band, {shelf_hours:.1f}h of shelf life remains"
        ),
    )


class CustodyEventKind(Enum):
    PACKED = "packed"
    DISPATCHED = "dispatched"
    HANDED_OVER = "handed_over"
    DELIVERED = "delivered"
    RETURNED = "returned"

    @classmethod
    def parse(cls, text: str) -> CustodyEventKind:
        return parse_enum(cls, text, field="custody_event_kind")
