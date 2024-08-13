"""Placement matrix: status, component band, and location kind."""

from __future__ import annotations

import pytest

from location_factory import make_location
from veinline.blood import ComponentType
from veinline.components import ComponentStatus
from veinline.locations import LocationKind, StorageLocation, band_within_spec
from veinline.placement import placement_refusal

K = LocationKind
S = ComponentStatus
C = ComponentType


FRIDGE = make_location(K.REFRIGERATOR, (2.0, 6.0))
TIGHT_FRIDGE = make_location(K.REFRIGERATOR, (3.0, 5.0))
FREEZER = make_location(K.FREEZER, (-40.0, -25.0))
INCUBATOR = make_location(K.PLATELET_INCUBATOR, (20.0, 24.0))
ROOM = make_location(K.ROOM_STORE, (20.0, 24.0))
QUAR_FRIDGE = make_location(K.QUARANTINE_STORE, (2.0, 6.0))
QUAR_FROZEN = make_location(K.QUARANTINE_STORE, (-40.0, -25.0))
BOX_FRIDGE = make_location(K.TRANSPORT_BOX, (2.0, 6.0))
BOX_PLATELET = make_location(K.TRANSPORT_BOX, (20.0, 24.0))
BOX_WIDE = make_location(K.TRANSPORT_BOX, (0.0, 10.0))


@pytest.mark.parametrize(
    ("status", "component", "dest", "refusal"),
    [
        # Available units: band containment plus kind rules.
        (S.AVAILABLE, C.RED_CELLS, FRIDGE, None),
        (S.AVAILABLE, C.RED_CELLS, TIGHT_FRIDGE, None),
        (S.AVAILABLE, C.WHOLE_BLOOD, BOX_FRIDGE, None),
        (S.AVAILABLE, C.RED_CELLS, FREEZER, "band_not_contained"),
        (S.AVAILABLE, C.RED_CELLS, BOX_WIDE, "band_not_contained"),
        (S.AVAILABLE, C.PLASMA, FREEZER, None),
        (S.AVAILABLE, C.CRYOPRECIPITATE, FRIDGE, "band_not_contained"),
        (S.AVAILABLE, C.PLATELETS, INCUBATOR, None),
        (S.AVAILABLE, C.PLATELETS, BOX_PLATELET, None),
        (S.AVAILABLE, C.PLATELETS, ROOM, "platelets_require_incubator"),
        (S.AVAILABLE, C.PLATELETS, FRIDGE, "platelets_require_incubator"),
        (S.AVAILABLE, C.RED_CELLS, QUAR_FRIDGE, "available_in_quarantine_store"),
        # Quarantined units: quarantine store only, band still applies.
        (S.QUARANTINED, C.RED_CELLS, QUAR_FRIDGE, None),
        (S.QUARANTINED, C.PLASMA, QUAR_FROZEN, None),
        (S.QUARANTINED, C.PLASMA, QUAR_FRIDGE, "band_not_contained"),
        (S.QUARANTINED, C.PLATELETS, INCUBATOR, "quarantined_requires_quarantine_store"),
        (S.QUARANTINED, C.RED_CELLS, FRIDGE, "quarantined_requires_quarantine_store"),
        # Disposal: quarantine only, band waived.
        (S.DISCARDED, C.RED_CELLS, QUAR_FROZEN, None),
        (S.EXPIRED, C.PLASMA, QUAR_FRIDGE, None),
        (S.DISCARDED, C.RED_CELLS, FRIDGE, "disposal_requires_quarantine"),
        (S.EXPIRED, C.PLATELETS, INCUBATOR, "disposal_requires_quarantine"),
        # Consumed units never move.
        (S.POOLED, C.PLATELETS, INCUBATOR, "unit_not_movable"),
        (S.POOLED, C.RED_CELLS, QUAR_FRIDGE, "unit_not_movable"),
        (S.SPLIT, C.RED_CELLS, FRIDGE, "unit_not_movable"),
        (S.SPLIT, C.PLASMA, QUAR_FROZEN, "unit_not_movable"),
        # Reserved/issued units move only through issue and transport.
        (S.RESERVED, C.RED_CELLS, FRIDGE, "unit_not_movable"),
        (S.ISSUED, C.RED_CELLS, QUAR_FRIDGE, "unit_not_movable"),
        # Returned units sit in quarantine until re-released.
        (S.RETURN_QUARANTINE, C.RED_CELLS, QUAR_FRIDGE, None),
        (S.RETURN_QUARANTINE, C.RED_CELLS, FRIDGE, "quarantined_requires_quarantine_store"),
    ],
)
def test_placement_matrix(
    status: ComponentStatus, component: ComponentType, dest: StorageLocation, refusal: str | None
) -> None:
    assert placement_refusal(status, component, dest) == refusal


def test_band_containment_boundaries() -> None:
    assert band_within_spec(make_location(K.TRANSPORT_BOX, (2.0, 6.0)), C.RED_CELLS)
    assert not band_within_spec(make_location(K.TRANSPORT_BOX, (1.9, 6.0)), C.RED_CELLS)
    assert not band_within_spec(make_location(K.TRANSPORT_BOX, (2.0, 6.1)), C.RED_CELLS)
    assert band_within_spec(make_location(K.TRANSPORT_BOX, (-35.0, -30.0)), C.PLASMA)
