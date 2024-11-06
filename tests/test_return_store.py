"""Unit returns: assessment, re-release, and discard."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, refused, seed_unit
from order_helpers import PLACED_AT, issued_order, seed_available_unit
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus, DiscardReason
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, StorageLocation
from veinline.return_store import ReturnStore, UnitReturn
from veinline.store import Store

RETURNED = PLACED_AT + timedelta(hours=8)


def make_fridge(store: Store, capacity: int = 10) -> str:
    fridge = StorageLocation(location_id="FRIDGE-1", name="Main fridge",
                             kind=LocationKind.REFRIGERATOR, temp_min_celsius=2.0,
                             temp_max_celsius=6.0, capacity_units=capacity)
    LocationStore(store).create_location(fridge, actor=ACTOR)
    return "FRIDGE-1"


def record_return(store: Store, unit_id: str = "U-1", *, seal_intact: bool = True,
                  temperatures: bool = True) -> UnitReturn:
    temps = {"minimum_celsius": 3.0, "maximum_celsius": 5.0} if temperatures else {}
    return ReturnStore(store).record_return(unit_id, actor=ACTOR, returned_at=RETURNED,
                                            seal_intact=seal_intact, return_id="RET-1", **temps)


def release_return(store: Store, location_id: str) -> UnitReturn:
    return ReturnStore(store).release_return("RET-1", location_id, actor=ACTOR, at=RETURNED)


def test_accepted_return_released_back_to_stock(store: Store) -> None:
    issued_order(store, quantity=1)
    record = record_return(store)
    assert record.accepted
    assert record.reason_code == "return_accepted"
    assert record.hospital_id == "H-1"
    assert fetch_unit(store, "U-1").status is ComponentStatus.RETURN_QUARANTINE
    released = release_return(store, make_fridge(store))
    assert released.status == "released"
    unit = fetch_unit(store, "U-1")
    assert unit.status is ComponentStatus.AVAILABLE
    assert unit.location_id == "FRIDGE-1"
    refused("return_not_pending", lambda: release_return(store, "FRIDGE-1"))


def test_refused_return_cannot_release_but_can_discard(store: Store) -> None:
    issued_order(store, quantity=1)
    record = record_return(store, seal_intact=False)
    assert not record.accepted
    assert record.reason_code == "seal_broken"
    refused("return_refused", lambda: release_return(store, make_fridge(store)))
    discarded = ReturnStore(store).discard_return("RET-1", actor=ACTOR, at=RETURNED,
                                                  reason=DiscardReason.QUALITY_FAILURE)
    assert discarded.status == "discarded"
    unit = fetch_unit(store, "U-1")
    assert unit.status is ComponentStatus.DISCARDED
    assert unit.discard_reason is DiscardReason.QUALITY_FAILURE


def test_return_without_temperature_evidence_refused(store: Store) -> None:
    issued_order(store, quantity=1)
    record = record_return(store, temperatures=False)
    assert record.reason_code == "temperature_not_recorded"


def test_return_of_unissued_unit_refused(store: Store) -> None:
    seed_available_unit(store, "U-9", group="A+")
    refused("unit_not_issued",
            lambda: ReturnStore(store).record_return("U-9", actor=ACTOR, returned_at=RETURNED,
                                                     seal_intact=True))
    refused("return_not_found", lambda: ReturnStore(store).get_return("RET-9"))


def test_return_of_issued_unit_without_issue_record_refused(store: Store) -> None:
    seed_unit(store, "U-9", None, status="issued")
    refused("issue_not_found", lambda: ReturnStore(store).record_return(
        "U-9", actor=ACTOR, returned_at=RETURNED, seal_intact=True))


def test_release_after_unit_expires_in_quarantine_refused(store: Store) -> None:
    issued_order(store, quantity=1)
    assert record_return(store).accepted
    fridge = make_fridge(store)
    refused("component_expired", lambda: ReturnStore(store).release_return(
        "RET-1", fridge, actor=ACTOR, at=RETURNED + timedelta(days=30)))
    assert fetch_unit(store, "U-1").status is ComponentStatus.RETURN_QUARANTINE


def test_release_into_full_location_refused(store: Store) -> None:
    issued_order(store, quantity=1)
    assert record_return(store).accepted
    fridge = make_fridge(store, capacity=1)
    seed_unit(store, "U-OTHER", None, status="available", location_id=fridge)
    refused("location_full", lambda: release_return(store, fridge))
    assert fetch_unit(store, "U-1").status is ComponentStatus.RETURN_QUARANTINE
