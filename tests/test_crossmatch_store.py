"""Crossmatch persistence and issue eligibility."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, refused
from order_helpers import PLACED_AT, order_line, place_order, seed_available_unit
from veinline.allocation import AllocationStatus
from veinline.allocation_store import AllocationStore
from veinline.blood import BloodGroup, ComponentType
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus
from veinline.crossmatch import CrossmatchMethod, CrossmatchRecord, CrossmatchResult
from veinline.crossmatch_store import CrossmatchStore
from veinline.order_store import OrderStore
from veinline.store import Store

AT = PLACED_AT + timedelta(hours=2)


def reserved_allocation(store: Store, **line_flags: object) -> str:
    seed_available_unit(store, "U-APOS", group="A+")
    place_order(store, (order_line(quantity=1, **line_flags),))
    outcome = AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=AT)
    return outcome.allocations[0].allocation_id


def record_xm(store: Store, allocation_id: str,
              result: CrossmatchResult = CrossmatchResult.COMPATIBLE) -> CrossmatchRecord:
    return CrossmatchStore(store).record_crossmatch(allocation_id, result=result, performed_at=AT,
                                                    performed_by="tech-1", actor=ACTOR, now=AT)


def test_serological_crossmatch_recorded_against_allocation(store: Store) -> None:
    allocation_id = reserved_allocation(store)
    record = record_xm(store, allocation_id)
    assert record.unit_id == "U-APOS"
    assert record.patient_ref == "PAT-77"
    assert record.expires_at == AT + timedelta(hours=72)
    assert CrossmatchStore(store).latest_crossmatch(allocation_id) == record


def test_incompatible_crossmatch_releases_unit(store: Store) -> None:
    allocation_id = reserved_allocation(store)
    record_xm(store, allocation_id, CrossmatchResult.INCOMPATIBLE)
    allocation = AllocationStore(store).get_allocation(allocation_id)
    assert allocation.status is AllocationStatus.RELEASED
    assert allocation.release_reason == "crossmatch incompatible"
    assert fetch_unit(store, "U-APOS").status is ComponentStatus.AVAILABLE


def test_crossmatch_plasma_refused(store: Store) -> None:
    seed_available_unit(store, "U-PLASMA", group="AB+", component="plasma")
    place_order(store, (order_line(quantity=1, component=ComponentType.PLASMA),))
    outcome = AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=AT)
    refused("crossmatch_not_applicable",
            lambda: record_xm(store, outcome.allocations[0].allocation_id))


def test_electronic_issue_requires_screen_and_confirmed_group(store: Store) -> None:
    allocation_id = reserved_allocation(store)
    refused("antibody_screen_not_negative",
            lambda: CrossmatchStore(store).electronic_issue(allocation_id, actor=ACTOR, at=AT))


def test_electronic_issue_recorded_when_eligible(store: Store) -> None:
    allocation_id = reserved_allocation(store, antibody_screen_negative=True,
                                        patient_group_confirmed=True)
    record = CrossmatchStore(store).electronic_issue(allocation_id, actor=ACTOR, at=AT)
    assert record.method is CrossmatchMethod.ELECTRONIC
    assert record.result is CrossmatchResult.COMPATIBLE


def test_issue_refusal_without_crossmatch(store: Store) -> None:
    allocation_id = reserved_allocation(store)
    allocation = AllocationStore(store).get_allocation(allocation_id)
    line = OrderStore(store).get_line(allocation.line_id)
    unit = fetch_unit(store, allocation.unit_id)
    crossmatches = CrossmatchStore(store)
    assert crossmatches.issue_refusal(allocation, line, unit, at=AT) == "crossmatch_required"
    record_xm(store, allocation_id)
    assert crossmatches.issue_refusal(allocation, line, unit, at=AT) is None
    stale = AT + timedelta(hours=72)
    assert crossmatches.issue_refusal(allocation, line, unit, at=stale) == "crossmatch_expired"


def test_crossmatch_on_released_allocation_refused(store: Store) -> None:
    allocation_id = reserved_allocation(store)
    AllocationStore(store).release_allocation(allocation_id, actor=ACTOR, at=AT,
                                              reason="sample redrawn")
    refused("allocation_not_reserved", lambda: record_xm(store, allocation_id))
    refused("allocation_not_reserved",
            lambda: CrossmatchStore(store).electronic_issue(allocation_id, actor=ACTOR, at=AT))


def test_issue_refusal_expired_and_group_incompatible(store: Store) -> None:
    allocation_id = reserved_allocation(store)
    allocation = AllocationStore(store).get_allocation(allocation_id)
    line = OrderStore(store).get_line(allocation.line_id)
    unit = fetch_unit(store, allocation.unit_id)
    crossmatches = CrossmatchStore(store)
    assert crossmatches.issue_refusal(allocation, line, unit,
                                      at=AT + timedelta(days=30)) == "component_expired"
    other_patient = order_line(patient_group=BloodGroup.B_NEG)
    assert crossmatches.issue_refusal(allocation, other_patient, unit,
                                      at=AT) == "group_incompatible"


def test_issue_refusal_none_for_plasma_without_crossmatch(store: Store) -> None:
    seed_available_unit(store, "U-PLASMA", group="AB+", component="plasma")
    place_order(store, (order_line(quantity=1, component=ComponentType.PLASMA),))
    outcome = AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=AT)
    allocation = outcome.allocations[0]
    line = OrderStore(store).get_line(allocation.line_id)
    unit = fetch_unit(store, allocation.unit_id)
    assert CrossmatchStore(store).issue_refusal(allocation, line, unit, at=AT) is None
