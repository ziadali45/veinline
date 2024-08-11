"""Hospital and order-line domain rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.orders import (
    Hospital,
    HospitalStatus,
    OrderLine,
    OrderStatus,
    Urgency,
    hospital_transition_refusal,
    normalise_antigens,
    validate_hospital,
    validate_order_line,
)

PLACED = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)


def make_line(**overrides: object) -> OrderLine:
    fields: dict[str, object] = {
        "line_id": "ORD-1-L1",
        "order_id": "ORD-1",
        "component_type": ComponentType.RED_CELLS,
        "patient_group": BloodGroup.A_POS,
        "patient_ref": "PAT-77",
        "quantity": 2,
        "required_by": PLACED + timedelta(hours=6),
    }
    fields.update(overrides)
    return OrderLine(**fields)  # type: ignore[arg-type]


def test_hospital_validation_normalises_text() -> None:
    hospital = validate_hospital(Hospital(" H-1 ", "  North General ", contact=" lab@north "))
    assert hospital.hospital_id == "H-1"
    assert hospital.name == "North General"
    assert hospital.contact == "lab@north"
    assert hospital.status is HospitalStatus.ACTIVE


@pytest.mark.parametrize(
    ("hospital", "code"),
    [
        (Hospital("H 1", "North"), "invalid_hospital_id"),
        (Hospital("H-1", "   "), "blank_hospital_name"),
    ],
)
def test_hospital_validation_refusals(hospital: Hospital, code: str) -> None:
    refused(code, lambda: validate_hospital(hospital))


@pytest.mark.parametrize(
    ("current", "target", "refusal"),
    [
        (HospitalStatus.ACTIVE, HospitalStatus.SUSPENDED, None),
        (HospitalStatus.SUSPENDED, HospitalStatus.ACTIVE, None),
        (HospitalStatus.SUSPENDED, HospitalStatus.CLOSED, None),
        (HospitalStatus.ACTIVE, HospitalStatus.ACTIVE, "hospital_status_unchanged"),
        (HospitalStatus.CLOSED, HospitalStatus.ACTIVE, "hospital_transition_forbidden"),
        (HospitalStatus.CLOSED, HospitalStatus.SUSPENDED, "hospital_transition_forbidden"),
    ],
)
def test_hospital_transitions(
    current: HospitalStatus, target: HospitalStatus, refusal: str | None
) -> None:
    assert hospital_transition_refusal(current, target) == refusal


def test_urgency_reservation_windows() -> None:
    assert Urgency.EMERGENCY.reservation_hours == 4
    assert Urgency.URGENT.reservation_hours == 24
    assert Urgency.ROUTINE.reservation_hours == 72
    assert Urgency.parse("urgent") is Urgency.URGENT
    refused("unknown_urgency", lambda: Urgency.parse("whenever"))


def test_order_status_open_states() -> None:
    assert OrderStatus.PLACED.is_open
    assert OrderStatus.PARTIALLY_ISSUED.is_open
    assert not OrderStatus.COMPLETED.is_open
    assert not OrderStatus.CANCELLED.is_open
    assert OrderStatus.parse("partially_allocated") is OrderStatus.PARTIALLY_ALLOCATED

