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

from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.failures import block
from veinline.locations import LocationKind, StorageLocation, band_within_spec


def placement_refusal(
    status: ComponentStatus, component: ComponentType, location: StorageLocation
) -> str | None:
    """Stable refusal code for placing a unit, or None when allowed.

    Rules, in check order: pooled/split units never move again, and
    neither do issued units (they are with a hospital) or reserved
    units (they move only through issue/transport, so a shelf move
    cannot quietly break an allocation); discarded/expired units may
    move only into quarantine for disposal segregation, with band
    containment waived because they will never be transfused;
    quarantined and return-quarantine units belong only in quarantine;
    available units never sit in quarantine; available platelets need
    an incubator or a validated transport box (a room store set to
    20..24 would pass band containment but has no agitation/monitoring);
    finally the location band must be contained in the component band.
    Location status (active only) is checked by the repository, which
    owns the current row.
    """
    refusal: str | None = None
    if status in (
        ComponentStatus.POOLED,
        ComponentStatus.SPLIT,
        ComponentStatus.ISSUED,
        ComponentStatus.RESERVED,
    ):
        refusal = "unit_not_movable"
    elif status in (ComponentStatus.DISCARDED, ComponentStatus.EXPIRED):
        if location.kind is not LocationKind.QUARANTINE_STORE:
            refusal = "disposal_requires_quarantine"
    elif (
        status in (ComponentStatus.QUARANTINED, ComponentStatus.RETURN_QUARANTINE)
        and location.kind is not LocationKind.QUARANTINE_STORE
    ):
        refusal = "quarantined_requires_quarantine_store"
    elif status is ComponentStatus.AVAILABLE and location.kind is LocationKind.QUARANTINE_STORE:
        refusal = "available_in_quarantine_store"
    elif (
        status is ComponentStatus.AVAILABLE
        and component is ComponentType.PLATELETS
        and location.kind not in (LocationKind.PLATELET_INCUBATOR, LocationKind.TRANSPORT_BOX)
    ):
        refusal = "platelets_require_incubator"
    elif not band_within_spec(location, component):
        refusal = "band_not_contained"
    return refusal


def require_placement(
    status: ComponentStatus, component: ComponentType, location: StorageLocation, *, unit_id: str
) -> None:
    refusal = placement_refusal(status, component, location)
    if refusal is not None:
        placement_msg = (
            f"unit {unit_id} ({status.value} {component.value}) cannot go in "
            f"{location.location_id} ({location.kind.value} "
            f"{location.temp_min_celsius}..{location.temp_max_celsius})"
        )
        block(placement_msg, refusal)


@dataclass(frozen=True)
class StockUnit:
    """The inventory view of a component unit row."""

    unit_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    status: ComponentStatus
    volume_ml: int
    expires_at: datetime
    location_id: str | None
