"""Unit returns: assessment, re-release, and discard."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, refused
from order_helpers import PLACED_AT, issued_order, seed_available_unit
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus, DiscardReason
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, StorageLocation
from veinline.return_store import ReturnStore
from veinline.store import Store

RETURNED = PLACED_AT + timedelta(hours=8)


def make_fridge(store: Store) -> str:
    LocationStore(store).create_location(
        StorageLocation(
            location_id="FRIDGE-1",
            name="Main fridge",
            kind=LocationKind.REFRIGERATOR,
            temp_min_celsius=2.0,
            temp_max_celsius=6.0,
            capacity_units=10,
        ),
        actor=ACTOR,
    )
    return "FRIDGE-1"


def test_accepted_return_released_back_to_stock(store: Store) -> None:
    issued_order(store, quantity=1)
    returns = ReturnStore(store)
    record = returns.record_return(
        "U-1",
        actor=ACTOR,
        returned_at=RETURNED,
        seal_intact=True,
        minimum_celsius=3.0,
        maximum_celsius=5.0,
        return_id="RET-1",
    )
    assert record.accepted
    assert record.reason_code == "return_accepted"
    assert record.hospital_id == "H-1"
    assert fetch_unit(store, "U-1").status is ComponentStatus.RETURN_QUARANTINE
    released = returns.release_return("RET-1", make_fridge(store), actor=ACTOR, at=RETURNED)
    assert released.status == "released"
    unit = fetch_unit(store, "U-1")
    assert unit.status is ComponentStatus.AVAILABLE
    assert unit.location_id == "FRIDGE-1"
    refused(
        "return_not_pending",
        lambda: returns.release_return("RET-1", "FRIDGE-1", actor=ACTOR, at=RETURNED),
    )


def test_refused_return_cannot_release_but_can_discard(store: Store) -> None:
    issued_order(store, quantity=1)
    returns = ReturnStore(store)
    record = returns.record_return(
        "U-1",
        actor=ACTOR,
        returned_at=RETURNED,
        seal_intact=False,
        minimum_celsius=3.0,
        maximum_celsius=5.0,
        return_id="RET-1",
    )
    assert not record.accepted
    assert record.reason_code == "seal_broken"
    refused(
        "return_refused",
        lambda: returns.release_return("RET-1", make_fridge(store), actor=ACTOR, at=RETURNED),
    )
    discarded = returns.discard_return(
        "RET-1", actor=ACTOR, reason=DiscardReason.QUALITY_FAILURE, at=RETURNED
    )
    assert discarded.status == "discarded"
    unit = fetch_unit(store, "U-1")
    assert unit.status is ComponentStatus.DISCARDED
    assert unit.discard_reason is DiscardReason.QUALITY_FAILURE


def test_return_without_temperature_evidence_refused(store: Store) -> None:
    issued_order(store, quantity=1)
    record = ReturnStore(store).record_return(
        "U-1", actor=ACTOR, returned_at=RETURNED, seal_intact=True, return_id="RET-1"
    )
    assert record.reason_code == "temperature_not_recorded"


def test_return_of_unissued_unit_refused(store: Store) -> None:
    seed_available_unit(store, "U-9", group="A+")
    refused(
        "unit_not_issued",
        lambda: ReturnStore(store).record_return(
            "U-9", actor=ACTOR, returned_at=RETURNED, seal_intact=True
        ),
    )
    refused("return_not_found", lambda: ReturnStore(store).get_return("RET-9"))
