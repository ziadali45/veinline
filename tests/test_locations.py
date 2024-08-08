"""Location validation: bands, envelopes, lifecycle transitions."""

from __future__ import annotations

import pytest

from conftest import refused
from location_factory import make_location
from veinline.locations import (
    LocationKind,
    LocationStatus,
    StorageLocation,
    location_transition_refusal,
    validate_location,
)

K = LocationKind


@pytest.mark.parametrize(
    ("kind", "band"),
    [
        (K.REFRIGERATOR, (2.0, 6.0)),
        (K.REFRIGERATOR, (3.0, 5.0)),
        (K.FREEZER, (-40.0, -25.0)),
        (K.PLATELET_INCUBATOR, (20.0, 24.0)),
        (K.QUARANTINE_STORE, (-40.0, 24.0)),
        (K.QUARANTINE_STORE, (2.0, 6.0)),
        (K.ROOM_STORE, (18.0, 25.0)),
        (K.TRANSPORT_BOX, (-30.0, -26.0)),
    ],
)
def test_valid_location_bands(kind: LocationKind, band: tuple[float, float]) -> None:
    checked = validate_location(make_location(kind, band))
    assert checked.band == band
    assert checked.status is LocationStatus.ACTIVE


@pytest.mark.parametrize(
    ("kind", "band", "code"),
    [
        (K.REFRIGERATOR, (1.0, 6.0), "band_outside_envelope"),
        (K.REFRIGERATOR, (2.0, 7.0), "band_outside_envelope"),
        (K.FREEZER, (-41.0, -25.0), "band_outside_envelope"),
        (K.FREEZER, (-40.0, -20.0), "band_outside_envelope"),
        (K.PLATELET_INCUBATOR, (19.0, 24.0), "band_outside_envelope"),
        (K.QUARANTINE_STORE, (-40.0, 25.0), "band_outside_envelope"),
        (K.ROOM_STORE, (17.0, 25.0), "band_outside_envelope"),
        (K.TRANSPORT_BOX, (-40.0, 24.5), "band_outside_envelope"),
        (K.REFRIGERATOR, (6.0, 2.0), "band_inverted"),
        (K.REFRIGERATOR, (4.0, 4.0), "band_inverted"),
    ],
)
def test_location_band_refusals(kind: LocationKind, band: tuple[float, float], code: str) -> None:
    refused(code, lambda: validate_location(make_location(kind, band)))


def test_location_validation_normalises_and_bounds_capacity() -> None:
    padded = StorageLocation(
        location_id=" FRIDGE-9 ",
        name="  Main fridge  ",
        kind=K.REFRIGERATOR,
        temp_min_celsius=2.0,
        temp_max_celsius=6.0,
        capacity_units=25,
        notes="  door seal checked ",
    )
    checked = validate_location(padded)
    assert (checked.location_id, checked.name) == ("FRIDGE-9", "Main fridge")
    assert checked.notes == "door seal checked"
    refused(
        "capacity_units_out_of_range",
        lambda: validate_location(make_location(K.REFRIGERATOR, (2.0, 6.0), capacity=0)),
    )
    refused(
        "blank_location_name",
        lambda: validate_location(StorageLocation("L-1", "   ", K.FREEZER, -40.0, -25.0, 5)),
    )
    refused(
        "invalid_location_id",
        lambda: validate_location(StorageLocation("bad id!", "Name", K.FREEZER, -40.0, -25.0, 5)),
    )
    refused(
        "band_not_numeric",
        lambda: validate_location(make_location(K.REFRIGERATOR, (float("nan"), 6.0))),
    )


def test_operator_set_band_kinds() -> None:
    assert K.QUARANTINE_STORE.operator_set_band
    assert K.TRANSPORT_BOX.operator_set_band
    assert not K.REFRIGERATOR.operator_set_band
    assert K.FREEZER.envelope == (-40.0, -25.0)


@pytest.mark.parametrize(
    ("current", "target", "refusal"),
    [
        (LocationStatus.ACTIVE, LocationStatus.MAINTENANCE, None),
        (LocationStatus.ACTIVE, LocationStatus.DECOMMISSIONED, None),
        (LocationStatus.MAINTENANCE, LocationStatus.ACTIVE, None),
        (LocationStatus.MAINTENANCE, LocationStatus.DECOMMISSIONED, None),
        (LocationStatus.ACTIVE, LocationStatus.ACTIVE, "location_status_unchanged"),
        (LocationStatus.MAINTENANCE, LocationStatus.MAINTENANCE, "location_status_unchanged"),
        (LocationStatus.DECOMMISSIONED, LocationStatus.ACTIVE, "location_transition_forbidden"),
        (
            LocationStatus.DECOMMISSIONED,
            LocationStatus.MAINTENANCE,
            "location_transition_forbidden",
        ),
        (LocationStatus.DECOMMISSIONED, LocationStatus.DECOMMISSIONED, "location_status_unchanged"),
    ],
)
def test_location_transition_matrix(
    current: LocationStatus, target: LocationStatus, refusal: str | None
) -> None:
    assert location_transition_refusal(current, target) == refusal
