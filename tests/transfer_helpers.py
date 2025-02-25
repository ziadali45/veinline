"""Seeding helpers for transfer tests: two sites, a box, stocked units."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from conftest import ACTOR, NOW
from inventory_helpers import add_location, fridge, place, quarantine, seed_stock_unit
from veinline.blood import BloodGroup, ComponentType
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus
from veinline.orders import Urgency
from veinline.store import Store
from veinline.transfer_store import TransferStore
from veinline.transfers import ReceiptReconciliation, TransferRequest, TransferStatus


def seed_sites(store: Store, *, north_capacity: int = 20, south_capacity: int = 20) -> None:
    fridge(store, "NORTH", capacity=north_capacity)
    fridge(store, "SOUTH", capacity=south_capacity)
    add_location(store, "BOX-1", LocationKind.TRANSPORT_BOX, band=(2.0, 6.0), capacity=10)
    quarantine(store, "QUAR-1", capacity=10)


def stock(store: Store, unit_id: str, location_id: str = "NORTH", *, days: float = 20,
          component_type: ComponentType = ComponentType.RED_CELLS,
          group: BloodGroup = BloodGroup.O_NEG) -> str:
    seed_stock_unit(store, unit_id, component_type=component_type, blood_group=group,
                    expires_at=NOW + timedelta(days=days))
    place(store, unit_id, location_id)
    return unit_id


def request(store: Store, transfer_id: str = "TR-1", *, quantity: int = 2,
            from_location: str = "NORTH", to_location: str = "SOUTH",
            component_type: ComponentType = ComponentType.RED_CELLS,
            group: BloodGroup = BloodGroup.O_NEG, at: datetime = NOW) -> TransferRequest:
    return TransferStore(store).request_transfer(TransferRequest(
        transfer_id=transfer_id, from_location_id=from_location, to_location_id=to_location,
        component_type=component_type, blood_group=group, quantity=quantity, urgency=Urgency.URGENT,
        status=TransferStatus.REQUESTED, requested_at=at, requested_by=ACTOR), actor=ACTOR)


def approved(store: Store, transfer_id: str = "TR-1", **changes: object) -> TransferRequest:
    request(store, transfer_id, **changes)  # type: ignore[arg-type]
    return TransferStore(store).approve_transfer(transfer_id, actor=ACTOR, at=NOW)


def picked(store: Store, transfer_id: str = "TR-1", **changes: object) -> TransferRequest:
    approved(store, transfer_id, **changes)
    return TransferStore(store).pick_transfer(
        transfer_id, actor=ACTOR, at=NOW, arrival_at=NOW + timedelta(hours=24))


def dispatched(store: Store, transfer_id: str = "TR-1", **changes: object) -> TransferRequest:
    picked(store, transfer_id, **changes)
    return TransferStore(store).dispatch_transfer(
        transfer_id, "BOX-1", actor=ACTOR, at=NOW + timedelta(hours=1), handed_to="courier-7")


@pytest.fixture()
def seeded(store: Store) -> Store:
    """Both sites, transport box, and quarantine store, no stock."""
    seed_sites(store)
    return store


@pytest.fixture()
def stocked(seeded: Store) -> Store:
    """Seeded sites plus U-1..U-3 at NORTH expiring in 10/11/12 days."""
    stock_series(seeded, 3)
    return seeded


def stock_series(store: Store, count: int, *, location_id: str = "NORTH",
                 start_days: int = 10) -> tuple[str, ...]:
    """Stock U-1..U-<count> at one site, expiry a day apart from start."""
    return tuple(stock(store, f"U-{index + 1}", location_id, days=start_days + index)
                 for index in range(count))


def receive(store: Store, transfer_id: str = "TR-1", *,
            at: datetime = NOW + timedelta(hours=6), **outcomes: object,
            ) -> tuple[TransferRequest, ReceiptReconciliation]:
    """Receive a dispatched transfer six hours after dispatch by default."""
    return TransferStore(store).receive_transfer(
        transfer_id, actor=ACTOR, at=at, **outcomes)  # type: ignore[arg-type]


def set_target(store: Store, location_id: str, target_units: int, *,
               component_type: ComponentType = ComponentType.RED_CELLS,
               group: BloodGroup = BloodGroup.O_NEG) -> None:
    TransferStore(store).set_site_target(
        location_id, component_type, group, target_units, actor=ACTOR)


@pytest.fixture()
def requested(seeded: Store) -> TransferRequest:
    """TR-1 requested: two O- red cells NORTH -> SOUTH, urgent."""
    return request(seeded)


def set_location_status(store: Store, location_id: str, status: LocationStatus) -> None:
    LocationStore(store).transition_location(location_id, status, actor=ACTOR)
