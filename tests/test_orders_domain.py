"""Hospital and order-line domain rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.orders import (
    Hospital,
    HospitalOrder,
    HospitalStatus,
    LineProgress,
    OrderLine,
    OrderStatus,
    Urgency,
    derive_order_status,
    hospital_transition_refusal,
    normalise_antigens,
    order_cancel_refusal,
    validate_hospital,
    validate_order,
    validate_order_line,
)

PLACED = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
HS = HospitalStatus
OS = OrderStatus


def make_line(**overrides: object) -> OrderLine:
    fields: dict[str, object] = {"line_id": "ORD-1-L1", "order_id": "ORD-1",
        "component_type": ComponentType.RED_CELLS, "patient_group": BloodGroup.A_POS,
        "patient_ref": "PAT-77", "quantity": 2, "required_by": PLACED + timedelta(hours=6)}
    fields.update(overrides)
    return OrderLine(**fields)  # type: ignore[arg-type]


def test_hospital_validation_normalises_text() -> None:
    hospital = validate_hospital(Hospital(" H-1 ", "  North General ", contact=" lab@north "))
    assert hospital.hospital_id == "H-1"
    assert hospital.name == "North General"
    assert hospital.contact == "lab@north"
    assert hospital.status is HospitalStatus.ACTIVE


@pytest.mark.parametrize(("hospital", "code"), [
    (Hospital("H 1", "North"), "invalid_hospital_id"),
    (Hospital("H-1", "   "), "blank_hospital_name")])
def test_hospital_validation_refusals(hospital: Hospital, code: str) -> None:
    refused(code, lambda: validate_hospital(hospital))


@pytest.mark.parametrize(("current", "target", "refusal"), [
    (HS.ACTIVE, HS.SUSPENDED, None), (HS.SUSPENDED, HS.ACTIVE, None),
    (HS.SUSPENDED, HS.CLOSED, None),
    (HS.ACTIVE, HS.ACTIVE, "hospital_status_unchanged"),
    (HS.CLOSED, HS.ACTIVE, "hospital_transition_forbidden"),
    (HS.CLOSED, HS.SUSPENDED, "hospital_transition_forbidden")])
def test_hospital_transitions(current: HospitalStatus, target: HospitalStatus,
                              refusal: str | None) -> None:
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


def test_antigen_names_are_case_sensitive() -> None:
    assert normalise_antigens((" C ", "c", "K")) == ("C", "c", "K")
    refused("unknown_antigen", lambda: normalise_antigens(("kell",)))
    refused("duplicate_antigen_requirement", lambda: normalise_antigens(("K", " K ")))


def test_order_line_validation_normalises() -> None:
    line = validate_order_line(make_line(patient_ref=" PAT-77 ", required_antigens=("K",),
                                         notes="  theatre 3 "), placed_at=PLACED)
    assert line.patient_ref == "PAT-77"
    assert line.notes == "theatre 3"
    assert line.required_antigens == ("K",)


@pytest.mark.parametrize(("overrides", "code"), [
    ({"quantity": 0}, "order_quantity_out_of_range"),
    ({"quantity": 101}, "order_quantity_out_of_range"),
    ({"required_by": PLACED}, "required_by_not_future"),
    ({"patient_ref": "John Smith"}, "invalid_patient_ref"),
    ({"component_type": ComponentType.PLASMA, "irradiated_required": True},
     "irradiation_not_applicable"),
    ({"component_type": ComponentType.PLATELETS, "washed_required": True},
     "washing_not_applicable")])
def test_order_line_refusals(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_order_line(make_line(**overrides), placed_at=PLACED))


def test_order_line_naive_required_by_refused() -> None:
    line = replace(make_line(), required_by=datetime(2026, 12, 24, 15, 0))
    refused("naive_datetime", lambda: validate_order_line(line, placed_at=PLACED))


def make_order(**overrides: object) -> HospitalOrder:
    fields: dict[str, object] = {"order_id": "ORD-1", "hospital_id": "H-1", "status": OS.PLACED,
        "urgency": Urgency.URGENT, "placed_at": PLACED,
        "required_by": PLACED + timedelta(hours=12), "placed_by": "lab-north"}
    fields.update(overrides)
    return HospitalOrder(**fields)  # type: ignore[arg-type]


def test_validate_order_normalises_and_keeps_lines() -> None:
    order, lines = validate_order(make_order(notes="  theatre list "), (make_line(),))
    assert order.notes == "theatre list"
    assert [line.line_id for line in lines] == ["ORD-1-L1"]


@pytest.mark.parametrize(("order", "lines", "code"), [
    (make_order(status=OS.ALLOCATED), (make_line(),), "order_must_start_placed"),
    (make_order(required_by=PLACED), (make_line(),), "required_by_not_future"),
    (make_order(), (), "order_without_lines"),
    (make_order(), (make_line(), make_line()), "duplicate_order_line"),
    (make_order(), (make_line(order_id="ORD-2"),), "order_line_mismatch"),
    (make_order(), (make_line(required_by=PLACED + timedelta(hours=13)),),
     "line_required_by_after_order"),
    (make_order(placed_by=" "), (make_line(),), "blank_placed_by")])
def test_validate_order_refusals(order: HospitalOrder, lines: tuple[OrderLine, ...],
                                 code: str) -> None:
    refused(code, lambda: validate_order(order, lines))


def progress(quantity: int, allocated: int, issued: int) -> LineProgress:
    return LineProgress("ORD-1-L1", quantity, allocated, issued)


@pytest.mark.parametrize(("current", "lines", "expected"), [
    (OS.PLACED, (progress(2, 0, 0),), OS.PLACED),
    (OS.PLACED, (progress(2, 1, 0),), OS.PARTIALLY_ALLOCATED),
    (OS.PLACED, (progress(2, 2, 0),), OS.ALLOCATED),
    (OS.ALLOCATED, (progress(2, 1, 1),), OS.PARTIALLY_ISSUED),
    (OS.ALLOCATED, (progress(2, 0, 2),), OS.ISSUED),
    (OS.ALLOCATED, (progress(2, 0, 0),), OS.PLACED),
    (OS.CANCELLED, (progress(2, 2, 0),), OS.CANCELLED),
    (OS.COMPLETED, (progress(2, 0, 0),), OS.COMPLETED),
    (OS.PLACED, (progress(2, 2, 0), LineProgress("ORD-1-L2", 1, 0, 0)),
     OS.PARTIALLY_ALLOCATED)])
def test_derive_order_status(current: OrderStatus, lines: tuple[LineProgress, ...],
                             expected: OrderStatus) -> None:
    assert derive_order_status(current, lines) is expected


def test_line_progress_shortfall() -> None:
    assert progress(4, 1, 2).shortfall == 1
    assert progress(4, 2, 2).fully_covered
    assert not progress(4, 2, 2).fully_issued
    assert progress(4, 0, 4).fully_issued


@pytest.mark.parametrize(("current", "lines", "refusal"), [
    (OS.PLACED, (progress(2, 1, 0),), None), (OS.ALLOCATED, (progress(2, 2, 0),), None),
    (OS.PARTIALLY_ISSUED, (progress(2, 1, 1),), "order_has_issued_units"),
    (OS.CANCELLED, (progress(2, 0, 0),), "order_already_cancelled"),
    (OS.COMPLETED, (progress(2, 0, 2),), "order_already_completed")])
def test_order_cancel_refusal(current: OrderStatus, lines: tuple[LineProgress, ...],
                              refusal: str | None) -> None:
    assert order_cancel_refusal(current, lines) == refusal


def test_order_line_count_cap_is_exactly_fifty() -> None:
    fifty = tuple(make_line(line_id=f"ORD-1-L{index}") for index in range(1, 51))
    order, kept = validate_order(make_order(), fifty)
    assert order.order_id == "ORD-1" and kept[-1].line_id == "ORD-1-L50"
    fifty_one = (*fifty, make_line(line_id="ORD-1-L51"))
    refused("too_many_order_lines", lambda: validate_order(make_order(), fifty_one))
