"""Remote fridge par levels and snapshot validation, exact."""

from __future__ import annotations

from fractions import Fraction

import pytest

from conftest import refused
from remote_issue_helpers import make_issue, make_stock
from veinline.blood import BloodGroup, ComponentType
from veinline.remote_issue import ParStatus, assess_par, validate_issue, validate_stock


def test_at_par_exact() -> None:
    result = assess_par(make_stock())
    assert result.status is ParStatus.AT_PAR and not result.below_par
    assert (result.total_on_hand, result.total_par) == (18, 18)
    assert result.fill_rate == Fraction(1) and result.shortfall == 0
    assert [item.fill_rate for item in result.groups] == [Fraction(1)] * 4
    assert result.below_par_groups == () and result.empty_groups == ()


def test_below_par_shortfall_surplus_and_fill_exact() -> None:
    stock = make_stock(o_neg_on_hand=3, o_pos_on_hand=8, a_neg_on_hand=1,
                       a_pos_on_hand=3)
    result = assess_par(stock)
    assert result.status is ParStatus.BELOW_PAR
    assert result.total_on_hand == 15 and result.fill_rate == Fraction(5, 6)
    assert result.shortfall == 1 + 1 + 3 and result.surplus == 2
    assert result.below_par_groups == (BloodGroup.O_NEG, BloodGroup.A_NEG,
                                       BloodGroup.A_POS)
    by_group = {item.group: item for item in result.groups}
    assert by_group[BloodGroup.O_NEG].fill_rate == Fraction(3, 4)
    assert by_group[BloodGroup.O_POS].surplus == 2
    assert by_group[BloodGroup.A_POS].shortfall == 3


def test_critical_when_o_neg_empty_or_fill_under_half() -> None:
    empty_o_neg = assess_par(make_stock(o_neg_on_hand=0))
    assert empty_o_neg.status is ParStatus.CRITICAL
    assert empty_o_neg.empty_groups == (BloodGroup.O_NEG,)
    # Fill exactly half is below par, not critical; under half is.
    half = assess_par(make_stock(o_neg_on_hand=2, o_pos_on_hand=3,
                                 a_neg_on_hand=1, a_pos_on_hand=3))
    assert half.fill_rate == Fraction(1, 2) and half.status is ParStatus.BELOW_PAR
    under = assess_par(make_stock(o_neg_on_hand=2, o_pos_on_hand=3,
                                  a_neg_on_hand=1, a_pos_on_hand=2))
    assert under.fill_rate == Fraction(4, 9) and under.status is ParStatus.CRITICAL


@pytest.mark.parametrize(("overrides", "code"), [
    ({"component_type": ComponentType.PLASMA}, "remote_component_unsupported"),
    ({"o_neg_par": 0}, "o_neg_par_out_of_range"),
    ({"o_pos_on_hand": -1}, "o_pos_on_hand_out_of_range"),
    ({"expiring_within_48h": 19}, "expiring_exceeds_on_hand"),
    ({"expired_wasted": 99}, "wastage_exceeds_received"),
    ({"current_temperature_celsius": Fraction(9)}, "temperature_range_incoherent"),
    ({"longest_excursion_minutes": 5}, "excursion_minutes_incoherent"),
    ({"max_temperature_celsius": Fraction(13, 2)}, "excursion_minutes_missing"),
    ({"minutes_out_of_band": 5, "longest_excursion_minutes": 5},
     "excursion_minutes_unexplained"),
    ({"readings_recorded": 49}, "readings_exceed_expected"),
    ({"readings_expected": 0}, "readings_expected_out_of_range"),
    ({"expected_daily_use": Fraction(0)}, "expected_daily_use_out_of_range"),
    ({"fridge_id": "bad fridge!"}, "invalid_fridge_id"),
    ({"site_name": "  "}, "blank_site_name"),
])
def test_validate_stock_refusals(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_stock(make_stock(**overrides)))


def test_validate_stock_and_issue_normalise() -> None:
    stock = validate_stock(make_stock(site_name=" Theatre fridge "))
    assert stock.site_name == "Theatre fridge"
    issue = validate_issue(make_issue(patient_ref=" PAT-1 ", notes=" theatre "))
    assert issue.patient_ref == "PAT-1" and issue.notes == "theatre"
    refused("units_requested_out_of_range",
            lambda: validate_issue(make_issue(units_requested=0)))
    refused("blank_patient_ref", lambda: validate_issue(make_issue(patient_ref=" ")))
    refused("sample_age_minutes_out_of_range",
            lambda: validate_issue(make_issue(sample_age_minutes=-1)))
