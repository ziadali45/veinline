"""Directed persistence: audited requests, deferral honoured."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

from conftest import ACTOR, audit_values, make_donor, refused
from veinline import directed as dd
from veinline.blood import BloodGroup, ComponentType
from veinline.directed_store import DirectedStore
from veinline.store import Store

AT = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)


def request() -> dd.DirectedRequest:
    return dd.DirectedRequest(
        request_id="DR-1", patient_ref="PAT-9", patient_group=BloodGroup.A_POS,
        component_type=ComponentType.RED_CELLS, units_requested=2,
        needed_by=date(2027, 1, 15), requested_on=date(2027, 1, 1))


def donation(donation_id: str = "DD-1", donor_id: str = "D-1",
             **changes: object) -> dd.DirectedDonation:
    values: dict[str, object] = {
        "donation_id": donation_id, "request_id": "DR-1", "donor_id": donor_id,
        "donor_group": BloodGroup.O_NEG, "relationship": dd.Relationship.SIBLING,
        "donated_on": date(2027, 1, 10)}
    values.update(changes)
    return dd.DirectedDonation(**values)  # type: ignore[arg-type]


def opened(store: Store) -> DirectedStore:
    area = DirectedStore(store)
    area.open_request(request(), at=AT, actor=ACTOR)
    return area


def test_record_flow_audited_without_exclusion_detail(
        store_with_donor: Store) -> None:
    area = opened(store_with_donor)
    judged = area.record(donation(), at=AT, actor=ACTOR)
    assert judged.accepted and judged.irradiation_required
    excluded = area.record(
        donation("DD-2", confidential_exclusion=True), at=AT, actor=ACTOR)
    assert not excluded.accepted
    assert excluded.reason_codes == ("confidential_unit_exclusion",)
    details = audit_values(store_with_donor, "detail")
    assert not any("exclusion" in str(detail) for detail in details)
    assert audit_values(store_with_donor, "action")[-3:] == [
        "directed.request", "directed.donation", "directed.donation"]


def test_deferred_donor_refused_for_relative_too(store: Store) -> None:
    store.add_donor(replace(make_donor(), permanently_deferred=True,
                               deferral_reason="permanent"), actor=ACTOR,
                    today=date(2027, 1, 1))
    area = opened(store)
    judged = area.record(donation(), at=AT, actor=ACTOR)
    assert not judged.accepted
    assert judged.reason_codes == ("donor_not_eligible",)


def test_store_refusals_and_listing(store_with_donor: Store) -> None:
    area = opened(store_with_donor)
    refused("duplicate_directed_request",
            lambda: area.open_request(request(), at=AT, actor=ACTOR))
    refused("directed_request_not_found",
            lambda: area.record(donation(request_id="DR-9"), at=AT, actor=ACTOR))
    refused("donor_not_found",
            lambda: area.record(donation(donor_id="D-9"), at=AT, actor=ACTOR))
    area.record(donation(), at=AT, actor=ACTOR)
    refused("duplicate_directed_donation",
            lambda: area.record(donation(), at=AT, actor=ACTOR))
    assert [item.request_id for item in area.list_requests(
        status=dd.RequestStatus.OPEN)] == ["DR-1"]
    assert len(area.assessment("DR-1")) == 1
