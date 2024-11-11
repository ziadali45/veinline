"""Shipment packing, custody, temperature evidence, and delivery."""

from __future__ import annotations

from datetime import datetime, timedelta

from conftest import ACTOR, refused
from order_helpers import PLACED_AT, issued_order, make_transport_box
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.delivery_store import DeliveryOutcome, DeliveryStore
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus, StorageLocation
from veinline.order_store import OrderStore
from veinline.orders import OrderStatus
from veinline.return_store import ReturnStore
from veinline.store import Store
from veinline.transport import CustodyEventKind, ShipmentStatus
from veinline.transport_store import TransportStore

AT = PLACED_AT + timedelta(hours=3)
HOUR = timedelta(hours=1)


def packed_shipment(store: Store, quantity: int = 2) -> str:
    issued_order(store, quantity=quantity)
    make_transport_box(store)
    shipment = TransportStore(store).pack_shipment("ISS-1", "BOX-1", actor=ACTOR, at=AT,
                                                   shipment_id="SHP-1")
    return shipment.shipment_id


def dispatch(store: Store, shipment_id: str) -> None:
    TransportStore(store).dispatch_shipment(shipment_id, actor=ACTOR, handed_to="courier-7", at=AT)


def deliver(store: Store, shipment_id: str, at: datetime) -> DeliveryOutcome:
    return DeliveryStore(store).deliver_shipment(shipment_id, actor=ACTOR,
                                                 received_by="lab-north", at=at)


def record_temp(store: Store, shipment_id: str, at: datetime, celsius: float) -> None:
    DeliveryStore(store).record_temperature(shipment_id, observed_at=at, celsius=celsius,
                                            actor=ACTOR)


def test_pack_dispatch_handover_deliver_completes_order(store: Store) -> None:
    shipment_id = packed_shipment(store)
    transport = TransportStore(store)
    assert fetch_unit(store, "U-1").location_id == "BOX-1"
    dispatch(store, shipment_id)
    transport.handover_shipment(shipment_id, actor=ACTOR, handed_to="hospital-porter",
                                at=AT + HOUR)
    record_temp(store, shipment_id, AT, 4.0)
    record_temp(store, shipment_id, AT + HOUR, 5.5)
    outcome = deliver(store, shipment_id, AT + 2 * HOUR)
    assert outcome.shipment.status is ShipmentStatus.DELIVERED
    assert not outcome.excursion
    assert outcome.quarantined_unit_ids == ()
    assert OrderStore(store).get_order("ORD-1").order.status is OrderStatus.COMPLETED
    kinds = [event.kind for event in transport.custody_trail(shipment_id)]
    assert kinds == [CustodyEventKind.PACKED, CustodyEventKind.DISPATCHED,
                     CustodyEventKind.HANDED_OVER, CustodyEventKind.DELIVERED]


def test_delivery_without_temperature_evidence_refused(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    dispatch(store, shipment_id)
    refused("temperature_not_recorded", lambda: deliver(store, shipment_id, AT))


def test_excursion_on_arrival_quarantines_units(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    dispatch(store, shipment_id)
    record_temp(store, shipment_id, AT, 4.0)
    record_temp(store, shipment_id, AT + timedelta(minutes=30), 9.0)
    outcome = deliver(store, shipment_id, AT + HOUR)
    assert outcome.excursion
    assert outcome.quarantined_unit_ids == ("U-1",)
    assert fetch_unit(store, "U-1").status is ComponentStatus.RETURN_QUARANTINE
    assert outcome.assessments[0].worst_deviation_celsius == 3.0


def test_pack_refuses_non_box_and_over_capacity(store: Store) -> None:
    issued_order(store, quantity=2)
    fridge = StorageLocation(location_id="FRIDGE-1", name="Fridge", kind=LocationKind.REFRIGERATOR,
                             temp_min_celsius=2.0, temp_max_celsius=6.0, capacity_units=10)
    LocationStore(store).create_location(fridge, actor=ACTOR)
    transport = TransportStore(store)
    refused("not_a_transport_box",
            lambda: transport.pack_shipment("ISS-1", "FRIDGE-1", actor=ACTOR, at=AT))
    make_transport_box(store, capacity=1)
    refused("box_over_capacity",
            lambda: transport.pack_shipment("ISS-1", "BOX-1", actor=ACTOR, at=AT))


def test_cancel_packed_shipment_frees_units(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    transport = TransportStore(store)
    cancelled = transport.cancel_shipment(shipment_id, actor=ACTOR,
                                          reason="courier unavailable", at=AT)
    assert cancelled.status is ShipmentStatus.CANCELLED
    assert fetch_unit(store, "U-1").location_id is None
    refused("shipment_transition_forbidden", lambda: dispatch(store, shipment_id))
    # The unit can be packed again after cancellation.
    repacked = transport.pack_shipment("ISS-1", "BOX-1", actor=ACTOR, at=AT, shipment_id="SHP-2")
    assert repacked.status is ShipmentStatus.PACKED


def test_duplicate_temperature_instant_refused(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    record_temp(store, shipment_id, AT, 4.0)
    refused("duplicate_temperature_observation",
            lambda: record_temp(store, shipment_id, AT, 4.5))
    readings = DeliveryStore(store).temperatures(shipment_id)
    assert [(r.observed_at, r.celsius) for r in readings] == [(AT, 4.0)]


def test_pack_refusals_for_box_units_and_band(store: Store) -> None:
    issued_order(store, quantity=2)
    make_transport_box(store)
    locations = LocationStore(store)
    transport = TransportStore(store)
    locations.transition_location("BOX-1", LocationStatus.MAINTENANCE, actor=ACTOR)
    refused("box_not_active",
            lambda: transport.pack_shipment("ISS-1", "BOX-1", actor=ACTOR, at=AT))
    locations.transition_location("BOX-1", LocationStatus.ACTIVE, actor=ACTOR)
    refused("shipment_without_units", lambda: transport.pack_shipment(
        "ISS-1", "BOX-1", actor=ACTOR, at=AT, unit_ids=("U-1", "U-1")))
    refused("unit_not_on_issue", lambda: transport.pack_shipment(
        "ISS-1", "BOX-1", actor=ACTOR, at=AT, unit_ids=("U-9",)))
    warm = StorageLocation(location_id="BOX-2", name="Warm box", kind=LocationKind.TRANSPORT_BOX,
                           temp_min_celsius=20.0, temp_max_celsius=24.0, capacity_units=10)
    locations.create_location(warm, actor=ACTOR)
    refused("band_not_contained", lambda: transport.pack_shipment(
        "ISS-1", "BOX-2", actor=ACTOR, at=AT, unit_ids=("U-1",)))
    transport.pack_shipment("ISS-1", "BOX-1", actor=ACTOR, at=AT, shipment_id="SHP-1",
                            unit_ids=("U-1",))
    refused("unit_already_shipped", lambda: transport.pack_shipment(
        "ISS-1", "BOX-1", actor=ACTOR, at=AT, shipment_id="SHP-2", unit_ids=("U-1",)))
    ReturnStore(store).record_return("U-2", actor=ACTOR, returned_at=AT, seal_intact=True,
                                     minimum_celsius=3.0, maximum_celsius=5.0)
    refused("unit_not_issued", lambda: transport.pack_shipment(
        "ISS-1", "BOX-1", actor=ACTOR, at=AT, shipment_id="SHP-3", unit_ids=("U-2",)))
    listed = transport.list_shipments(hospital_id="H-1", status=ShipmentStatus.PACKED)
    assert [shipment.shipment_id for shipment in listed] == ["SHP-1"]


def test_handover_cancel_and_temperature_on_cancelled(store: Store) -> None:
    shipment_id = packed_shipment(store, quantity=1)
    transport = TransportStore(store)
    refused("shipment_not_in_transit", lambda: transport.handover_shipment(
        shipment_id, actor=ACTOR, handed_to="porter", at=AT))
    refused("cancel_reason_required", lambda: transport.cancel_shipment(
        shipment_id, actor=ACTOR, reason="  ", at=AT))
    transport.cancel_shipment(shipment_id, actor=ACTOR, reason="courier unavailable", at=AT)
    refused("shipment_cancelled", lambda: record_temp(store, shipment_id, AT, 4.0))
    assert DeliveryStore(store).temperatures(shipment_id) == ()


def test_partial_delivery_leaves_order_issued(store: Store) -> None:
    issued_order(store, quantity=2)
    make_transport_box(store)
    TransportStore(store).pack_shipment("ISS-1", "BOX-1", actor=ACTOR, at=AT,
                                        shipment_id="SHP-1", unit_ids=("U-1",))
    dispatch(store, "SHP-1")
    record_temp(store, "SHP-1", AT, 4.0)
    outcome = deliver(store, "SHP-1", AT + HOUR)
    assert outcome.shipment.status is ShipmentStatus.DELIVERED
    assert OrderStore(store).get_order("ORD-1").order.status is OrderStatus.ISSUED
