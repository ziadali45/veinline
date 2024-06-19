"""Unit placement rules: which units may sit in which locations.

Placement is decided here, purely, from three facts: the unit's
status, its component type's storage band (``COMPONENT_SPECS`` via
``locations.band_within_spec``), and the destination location. The
repository re-reads those facts inside its transaction and asks this
module; it never re-implements the rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from veinline.blood import BloodGroup, ComponentType
from veinline.errors import ConflictError
from veinline.locations import LocationKind, StorageLocation, band_within_spec
from veinline.validation import parse_enum


class UnitStatus(Enum):
    """Component unit lifecycle states owned by the components area.

    Inventory only reads status to decide placement; transitions other
    than the expiry sweep and excursion hold belong to that area.
    """

    QUARANTINED = "quarantined"
    AVAILABLE = "available"
    DISCARDED = "discarded"
    EXPIRED = "expired"
    POOLED = "pooled"
    SPLIT = "split"

    @classmethod
    def parse(cls, text: str) -> UnitStatus:
        return parse_enum(cls, text, field="unit_status")

    @property
    def physically_stored(self) -> bool:
        """Pooled/split units were consumed into other units.

        They keep their row for traceability but occupy no shelf space,
        so capacity and occupancy counts exclude them.
        """
        return self not in (UnitStatus.POOLED, UnitStatus.SPLIT)


def placement_refusal(
    status: UnitStatus, component: ComponentType, location: StorageLocation
) -> str | None:
    """Stable refusal code for placing a unit, or None when allowed.

    Rules, in check order: pooled/split units never move again;
    discarded/expired units may move only into quarantine for disposal
    segregation, with band containment waived because they will never
    be transfused; quarantined units belong only in quarantine;
    available units never sit in quarantine; available platelets need
    an incubator or a validated transport box (a room store set to
    20..24 would pass band containment but has no agitation/monitoring);
    finally the location band must be contained in the component band.
    Location status (active only) is checked by the repository, which
    owns the current row.
    """
    refusal: str | None = None
    if status in (UnitStatus.POOLED, UnitStatus.SPLIT):
        refusal = "unit_not_movable"
    elif status in (UnitStatus.DISCARDED, UnitStatus.EXPIRED):
        if location.kind is not LocationKind.QUARANTINE_STORE:
            refusal = "disposal_requires_quarantine"
    elif status is UnitStatus.QUARANTINED and location.kind is not LocationKind.QUARANTINE_STORE:
        refusal = "quarantined_requires_quarantine_store"
    elif status is UnitStatus.AVAILABLE and location.kind is LocationKind.QUARANTINE_STORE:
        refusal = "available_in_quarantine_store"
    elif (
        status is UnitStatus.AVAILABLE
        and component is ComponentType.PLATELETS
        and location.kind not in (LocationKind.PLATELET_INCUBATOR, LocationKind.TRANSPORT_BOX)
    ):
        refusal = "platelets_require_incubator"
    elif not band_within_spec(location, component):
        refusal = "band_not_contained"
    return refusal


def require_placement(
    status: UnitStatus, component: ComponentType, location: StorageLocation, *, unit_id: str
) -> None:
    refusal = placement_refusal(status, component, location)
    if refusal is not None:
        placement_msg = (
            f"unit {unit_id} ({status.value} {component.value}) cannot go in "
            f"{location.location_id} ({location.kind.value} "
            f"{location.temp_min_celsius}..{location.temp_max_celsius})"
        )
        raise ConflictError(placement_msg, code=refusal)


@dataclass(frozen=True)
class StockUnit:
    """The inventory view of a component unit row."""

    unit_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    status: UnitStatus
    volume_ml: int
    expires_at: datetime
    location_id: str | None
