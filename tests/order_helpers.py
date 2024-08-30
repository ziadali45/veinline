"""Factories for hospital/order tests, shared across areas."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import ACTOR, seed_donation, seed_unit
from veinline.allocation_store import AllocationStore
from veinline.blood import BloodGroup, ComponentType
from veinline.crossmatch import CrossmatchResult
from veinline.crossmatch_store import CrossmatchStore
from veinline.hospital_store import HospitalStore
from veinline.issue_store import IssueStore
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, StorageLocation
from veinline.order_store import OrderDetail, OrderStore
from veinline.orders import Hospital, HospitalOrder, OrderLine, OrderStatus, Urgency
from veinline.store import Store

PLACED_AT = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)


def make_hospital(store: Store, hospital_id: str = "H-1") -> Hospital:
    return HospitalStore(store).create_hospital(
        Hospital(hospital_id, f"Hospital {hospital_id}"), actor=ACTOR
    )


def order_line(
    line_id: str = "ORD-1-L1",
    *,
    order_id: str = "ORD-1",
    component: ComponentType = ComponentType.RED_CELLS,
    patient_group: BloodGroup = BloodGroup.A_POS,
    patient_ref: str = "PAT-77",
    quantity: int = 2,
    required_by: datetime | None = None,
    **flags: object,
) -> OrderLine:
    return OrderLine(
        line_id=line_id,
        order_id=order_id,
        component_type=component,
        patient_group=patient_group,
        patient_ref=patient_ref,
        quantity=quantity,
        required_by=required_by or PLACED_AT + timedelta(hours=6),
        **flags,  # type: ignore[arg-type]
    )


def hospital_order(
    order_id: str = "ORD-1",
    *,
    hospital_id: str = "H-1",
    urgency: Urgency = Urgency.URGENT,
    placed_at: datetime = PLACED_AT,
    required_by: datetime | None = None,
) -> HospitalOrder:
    return HospitalOrder(
        order_id=order_id,
        hospital_id=hospital_id,
        status=OrderStatus.PLACED,
        urgency=urgency,
        placed_at=placed_at,
        required_by=required_by or placed_at + timedelta(hours=12),
        placed_by="lab-north",
    )


def seed_available_unit(
    store: Store,
    unit_id: str,
    *,
    group: str = "A+",
    component: str = "red_cells",
    expires_at: datetime | None = None,
    collected_at: datetime | None = None,
) -> str:
    """An available unit in stock, ready for allocation tests."""
    donation_id = f"DON-{unit_id}"
    if store.scalar("SELECT COUNT(*) FROM donations WHERE donation_id = ?", (donation_id,)) == 0:
        seed_donation(store, donation_id, blood_group=group)
    seed_unit(
        store,
        unit_id,
        donation_id,
        component_type=component,
        blood_group=group,
        status="available",
        collected_at=collected_at or PLACED_AT - timedelta(days=4),
        expires_at=expires_at or PLACED_AT + timedelta(days=20),
    )
    return unit_id


def issued_order(store: Store, quantity: int = 2) -> str:
    """An issued order ISS-1 with crossmatched red cells; returns issue id."""
    at = PLACED_AT + timedelta(hours=2)
    for index in range(quantity):
        seed_available_unit(store, f"U-{index + 1}", group="A+")
    place_order(store, (order_line(quantity=quantity),))
    outcome = AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=at)
    for allocation in outcome.allocations:
        CrossmatchStore(store).record_crossmatch(
            allocation.allocation_id,
            result=CrossmatchResult.COMPATIBLE,
            performed_at=at,
            performed_by="tech-1",
            actor=ACTOR,
            now=at,
        )
    IssueStore(store).issue_order("ORD-1", actor=ACTOR, at=at, issue_id="ISS-1")
    return "ISS-1"


def make_transport_box(store: Store, box_id: str = "BOX-1", capacity: int = 10) -> str:
    LocationStore(store).create_location(
        StorageLocation(
            location_id=box_id,
            name=f"Box {box_id}",
            kind=LocationKind.TRANSPORT_BOX,
            temp_min_celsius=2.0,
            temp_max_celsius=6.0,
            capacity_units=capacity,
        ),
        actor=ACTOR,
    )
    return box_id


def place_order(
    store: Store,
    lines: tuple[OrderLine, ...] | None = None,
    *,
    order_id: str = "ORD-1",
    urgency: Urgency = Urgency.URGENT,
) -> OrderDetail:
    """Place an order for H-1, creating the hospital on first use."""
    if store.scalar("SELECT COUNT(*) FROM hospitals WHERE hospital_id = 'H-1'") == 0:
        make_hospital(store)
    return OrderStore(store).place_order(
        hospital_order(order_id, urgency=urgency),
        lines if lines is not None else (order_line(order_id=order_id),),
        actor=ACTOR,
    )
