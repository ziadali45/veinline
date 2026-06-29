"""Directed donation assessment: eligibility, irradiation, exclusion."""

from __future__ import annotations

from datetime import date

import pytest

from veinline import directed as dd
from veinline.blood import BloodGroup, ComponentType
from veinline.errors import VeinlineError


def request(component: ComponentType = ComponentType.RED_CELLS) -> dd.DirectedRequest:
    return dd.DirectedRequest(
        request_id="DR-1", patient_ref="PAT-9", patient_group=BloodGroup.A_POS,
        component_type=component, units_requested=2,
        needed_by=date(2027, 1, 15), requested_on=date(2027, 1, 1))


def donation(group: BloodGroup = BloodGroup.O_NEG, **changes: object) -> dd.DirectedDonation:
    values: dict[str, object] = {
        "donation_id": "DD-1", "request_id": "DR-1", "donor_id": "D-1",
        "donor_group": group, "relationship": dd.Relationship.SIBLING,
        "donated_on": date(2027, 1, 10)}
    values.update(changes)
    return dd.DirectedDonation(**values)  # type: ignore[arg-type]


def test_compatible_eligible_sibling_accepted_with_irradiation() -> None:
    judged = dd.assess_donation(request(), donation(), donor_eligible=True)
    assert judged.accepted and judged.usable_for_patient
    assert judged.irradiation_required and judged.reason_codes == ()


def test_plasma_needs_no_irradiation_but_cellular_always_does() -> None:
    plasma = dd.assess_donation(request(ComponentType.PLASMA),
                                donation(BloodGroup.AB_POS), donor_eligible=True)
    assert plasma.accepted and not plasma.irradiation_required
    with pytest.raises(VeinlineError) as caught:
        dd.require_irradiated(request(), donation())
    assert caught.value.code == "directed_irradiation_required"
    assert dd.require_irradiated(request(), donation(irradiated=True)).irradiated


def test_deferral_incompatibility_and_exclusion_each_refuse() -> None:
    cases = [
        (donation(), False, "donor_not_eligible"),
        (donation(BloodGroup.B_POS), True, "donor_group_incompatible"),
        (donation(confidential_exclusion=True), True,
         "confidential_unit_exclusion"),
        (donation(donated_on=date(2027, 1, 16)), True,
         "donated_after_needed_by"),
    ]
    for gift, eligible, code in cases:
        judged = dd.assess_donation(request(), gift, donor_eligible=eligible)
        assert not judged.accepted and not judged.usable_for_patient
        assert code in judged.reason_codes


def test_request_bounds_and_closure_are_exact() -> None:
    with pytest.raises(VeinlineError) as caught:
        dd.validate_request(dd.DirectedRequest(
            request_id="DR-1", patient_ref="PAT-9",
            patient_group=BloodGroup.A_POS,
            component_type=ComponentType.RED_CELLS, units_requested=7,
            needed_by=date(2027, 1, 15), requested_on=date(2027, 1, 1)))
    assert caught.value.code == "directed_units_out_of_range"
    assert dd.reserve_review_on(request()) == date(2027, 1, 22)
    assert dd.close_request(request(), units_transfused=2,
                            on=date(2027, 1, 15)).status is dd.RequestStatus.FULFILLED
    assert dd.close_request(request(), units_transfused=1,
                            on=date(2027, 1, 23)).status is dd.RequestStatus.EXPIRED
    assert dd.close_request(request(), units_transfused=1,
                            on=date(2027, 1, 22)).status is dd.RequestStatus.OPEN
    assert dd.Relationship.SIBLING.is_blood_relative
    assert not dd.Relationship.FRIEND.is_blood_relative
