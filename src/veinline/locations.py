"""Storage locations: kinds, temperature bands, and lifecycle.

A location band must sit *inside* a component's permitted band
(``location.temp_min >= spec_min`` and ``location.temp_max <=
spec_max``), so storage can never drift outside the component's
limits while still reading "in band" for the location. A tighter
location band is always acceptable; a wider one never is.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum

from veinline.blood import COMPONENT_SPECS, ComponentType
from veinline.errors import ValidationError
from veinline.validation import parse_enum, require_identifier, require_int_range, require_text

MIN_CAPACITY_UNITS = 1
MAX_CAPACITY_UNITS = 100_000


class LocationKind(Enum):
    REFRIGERATOR = "refrigerator"
    FREEZER = "freezer"
    PLATELET_INCUBATOR = "platelet_incubator"
    QUARANTINE_STORE = "quarantine_store"
    ROOM_STORE = "room_store"
    TRANSPORT_BOX = "transport_box"

    @classmethod
    def parse(cls, text: str) -> LocationKind:
        return parse_enum(cls, text, field="location_kind")

    @property
    def envelope(self) -> tuple[float, float]:
        """Widest band a location of this kind may declare.

        Quarantine stores and transport boxes are operator-set within
        the full component range because either may have to hold any
        component type; the fixed kinds are bounded by the equipment.
        """
        return _KIND_ENVELOPES[self]

    @property
    def operator_set_band(self) -> bool:
        """True when no default band exists and the operator must set one."""
        return self in (LocationKind.QUARANTINE_STORE, LocationKind.TRANSPORT_BOX)


_KIND_ENVELOPES: dict[LocationKind, tuple[float, float]] = {
    LocationKind.REFRIGERATOR: (2.0, 6.0),
    LocationKind.FREEZER: (-40.0, -25.0),
    LocationKind.PLATELET_INCUBATOR: (20.0, 24.0),
    LocationKind.QUARANTINE_STORE: (-40.0, 24.0),
    LocationKind.ROOM_STORE: (18.0, 25.0),
    LocationKind.TRANSPORT_BOX: (-40.0, 24.0),
}


class LocationStatus(Enum):
    ACTIVE = "active"
    MAINTENANCE = "maintenance"
    DECOMMISSIONED = "decommissioned"

    @classmethod
    def parse(cls, text: str) -> LocationStatus:
        return parse_enum(cls, text, field="location_status")


# Decommissioned is terminal: equipment that left service never returns
# under the same identity, so its history stays unambiguous.
_LOCATION_TRANSITIONS: dict[LocationStatus, frozenset[LocationStatus]] = {
    LocationStatus.ACTIVE: frozenset({LocationStatus.MAINTENANCE, LocationStatus.DECOMMISSIONED}),
    LocationStatus.MAINTENANCE: frozenset({LocationStatus.ACTIVE, LocationStatus.DECOMMISSIONED}),
    LocationStatus.DECOMMISSIONED: frozenset(),
}


def location_transition_refusal(current: LocationStatus, target: LocationStatus) -> str | None:
    """Stable refusal code for a status change, or None when allowed."""
    if target is current:
        return "location_status_unchanged"
    if target not in _LOCATION_TRANSITIONS[current]:
        return "location_transition_forbidden"
    return None


@dataclass(frozen=True)
class StorageLocation:
    location_id: str
    name: str
    kind: LocationKind
    temp_min_celsius: float
    temp_max_celsius: float
    capacity_units: int
    status: LocationStatus = LocationStatus.ACTIVE
    notes: str = ""

    @property
    def band(self) -> tuple[float, float]:
        return (self.temp_min_celsius, self.temp_max_celsius)


def validate_location(location: StorageLocation) -> StorageLocation:
    """Return a normalised location or raise with a stable code."""
    location_id = require_identifier(location.location_id, "location_id")
    name = require_text(location.name, "location_name")
    low, high = location.temp_min_celsius, location.temp_max_celsius
    # NaN fails every comparison below, so reject it explicitly first.
    if low != low or high != high:  # noqa: PLR0124 - deliberate NaN check
        raise ValidationError("temperature band must be numeric", code="band_not_numeric")
    if low >= high:
        raise ValidationError(f"band {low}..{high} is inverted", code="band_inverted")
    envelope_low, envelope_high = location.kind.envelope
    if low < envelope_low or high > envelope_high:
        envelope_msg = (
            f"band {low}..{high} exceeds {location.kind.value} "
            f"envelope {envelope_low}..{envelope_high}"
        )
        raise ValidationError(envelope_msg, code="band_outside_envelope")
    capacity = require_int_range(
        location.capacity_units,
        "capacity_units",
        minimum=MIN_CAPACITY_UNITS,
        maximum=MAX_CAPACITY_UNITS,
    )
    return replace(
        location,
        location_id=location_id,
        name=name,
        capacity_units=capacity,
        notes=location.notes.strip(),
    )


def band_within_spec(location: StorageLocation, component: ComponentType) -> bool:
    """True when the location band is contained in the component band."""
    spec = COMPONENT_SPECS[component]
    return (
        location.temp_min_celsius >= spec.storage_min_celsius
        and location.temp_max_celsius <= spec.storage_max_celsius
    )
