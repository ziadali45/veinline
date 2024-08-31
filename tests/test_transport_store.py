"""Shipment packing, custody, temperature evidence, and delivery."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, refused
from order_helpers import PLACED_AT, issued_order, make_transport_box
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.delivery_store import DeliveryStore
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, StorageLocation
from veinline.order_store import OrderStore
from veinline.orders import OrderStatus
from veinline.store import Store
from veinline.transport import CustodyEventKind, ShipmentStatus
from veinline.transport_store import TransportStore

AT = PLACED_AT + timedelta(hours=3)


def packed_shipment(store: Store, quantity: int = 2) -> str:
    issued_order(store, quantity=quantity)
    make_transport_box(store)
    shipment = TransportStore(store).pack_shipment(
        "ISS-1", "BOX-1", actor=ACTOR, at=AT, shipment_id="SHP-1"
    )
    return shipment.shipment_id


def test_pack_dispatch_handover_deliver_completes_order(store: Store) -> None:
    shipment_id = packed_shipment(store)
    transport = TransportStore(store)
    delivery = DeliveryStore(store)
    assert fetch_unit(store, "U-1").location_id == "BOX-1"
    transport.dispatch_shipment(shipment_id, actor=ACTOR, handed_to="courier-7", at=AT)
    transport.handover_shipment(
        shipment_id, actor=ACTOR, handed_to="hospital-porter", at=AT + timedelta(hours=1)
    )
    delivery.record_temperature(shipment_id, observed_at=AT, celsius=4.0, actor=ACTOR)
    delivery.record_temperature(
        shipment_id, observed_at=AT + timedelta(hours=1), celsius=5.5, actor=ACTOR
    )
    outcome = delivery.deliver_shipment(
        shipment_id, actor=ACTOR, received_by="lab-north", at=AT + timedelta(hours=2)
    )
    assert outcome.shipment.status is ShipmentStatus.DELIVERED
    assert not outcome.excursion
    assert outcome.quarantined_unit_ids == ()
    assert OrderStore(store).get_order("ORD-1").order.status is OrderStatus.COMPLETED
    kinds = [event.kind for event in transport.custody_trail(shipment_id)]
    assert kinds == [
        CustodyEventKind.PACKED,
        CustodyEventKind.DISPATCHED,
        CustodyEventKind.HANDED_OVER,
        CustodyEventKind.DELIVERED,
    ]


def test_delivery_without_temperature_evidence_refused(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    TransportStore(store).dispatch_shipment(shipment_id, actor=ACTOR, handed_to="courier-7", at=AT)
    refused(
        "temperature_not_recorded",
        lambda: DeliveryStore(store).deliver_shipment(
            shipment_id, actor=ACTOR, received_by="lab-north", at=AT
        ),
    )


def test_excursion_on_arrival_quarantines_units(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    transport = TransportStore(store)
    delivery = DeliveryStore(store)
    transport.dispatch_shipment(shipment_id, actor=ACTOR, handed_to="courier-7", at=AT)
    delivery.record_temperature(shipment_id, observed_at=AT, celsius=4.0, actor=ACTOR)
    delivery.record_temperature(
        shipment_id, observed_at=AT + timedelta(minutes=30), celsius=9.0, actor=ACTOR
    )
    outcome = delivery.deliver_shipment(
        shipment_id, actor=ACTOR, received_by="lab-north", at=AT + timedelta(hours=1)
    )
    assert outcome.excursion
    assert outcome.quarantined_unit_ids == ("U-1",)
    assert fetch_unit(store, "U-1").status is ComponentStatus.RETURN_QUARANTINE
    assert outcome.assessments[0].worst_deviation_celsius == 3.0


def test_pack_refuses_non_box_and_over_capacity(store: Store) -> None:
    issued_order(store, quantity=2)
    LocationStore(store).create_location(
        StorageLocation(
            location_id="FRIDGE-1",
            name="Fridge",
            kind=LocationKind.REFRIGERATOR,
            temp_min_celsius=2.0,
            temp_max_celsius=6.0,
            capacity_units=10,
        ),
        actor=ACTOR,
    )
    transport = TransportStore(store)
    refused(
        "not_a_transport_box",
        lambda: transport.pack_shipment("ISS-1", "FRIDGE-1", actor=ACTOR, at=AT),
    )
    make_transport_box(store, capacity=1)
    refused(
        "box_over_capacity",
        lambda: transport.pack_shipment("ISS-1", "BOX-1", actor=ACTOR, at=AT),
    )


def test_cancel_packed_shipment_frees_units(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    transport = TransportStore(store)
    cancelled = transport.cancel_shipment(
        shipment_id, actor=ACTOR, reason="courier unavailable", at=AT
    )
    assert cancelled.status is ShipmentStatus.CANCELLED
    assert fetch_unit(store, "U-1").location_id is None
    refused(
        "shipment_transition_forbidden",
        lambda: transport.dispatch_shipment(shipment_id, actor=ACTOR, handed_to="courier-7", at=AT),
    )
    # The unit can be packed again after cancellation.
    repacked = transport.pack_shipment("ISS-1", "BOX-1", actor=ACTOR, at=AT, shipment_id="SHP-2")
    assert repacked.status is ShipmentStatus.PACKED


def test_duplicate_temperature_instant_refused(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    delivery = DeliveryStore(store)
    delivery.record_temperature(shipment_id, observed_at=AT, celsius=4.0, actor=ACTOR)
    refused(
        "duplicate_temperature_observation",
        lambda: delivery.record_temperature(shipment_id, observed_at=AT, celsius=4.5, actor=ACTOR),
    )
    readings = delivery.temperatures(shipment_id)
    assert [(r.observed_at, r.celsius) for r in readings] == [(AT, 4.0)]
