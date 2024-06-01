from datetime import date

import pytest

from veinline.blood import BloodGroup
from veinline.donors import Donor, Sex, evaluate_eligibility, validate_donor
from veinline.errors import ValidationError

TODAY = date(2026, 12, 24)


def make_donor(**overrides: object) -> Donor:
    facts: dict[str, object] = {
        "donor_id": "D-1",
        "full_name": "Ada Example",
        "blood_group": BloodGroup.O_NEG,
        "date_of_birth": date(1990, 4, 2),
        "sex": Sex.FEMALE,
        "weight_kg": 68.0,
    }
    facts.update(overrides)
    return Donor(**facts)  # type: ignore[arg-type]


def test_eligible_donor_passes() -> None:
    result = evaluate_eligibility(make_donor(), on=TODAY, haemoglobin_g_l=140)
    assert result.eligible
    assert result.reason_codes == ()
    assert result.reassess_on is None


def test_every_failed_rule_is_reported() -> None:
    donor = make_donor(date_of_birth=date(2012, 1, 1), weight_kg=41.0)
    result = evaluate_eligibility(donor, on=TODAY, haemoglobin_g_l=110)
    assert not result.eligible
    assert set(result.reason_codes) == {
        "under_minimum_age",
        "under_minimum_weight",
        "haemoglobin_below_threshold",
    }
    assert result.reassess_on == date(2030, 1, 1)


def test_missing_measurements_block_donation() -> None:
    donor = make_donor(weight_kg=None)
    result = evaluate_eligibility(donor, on=TODAY)
    assert "weight_not_recorded" in result.reason_codes
    assert "haemoglobin_not_measured" in result.reason_codes


def test_whole_blood_interval_sets_reassess_date() -> None:
    result = evaluate_eligibility(
        make_donor(),
        on=TODAY,
        haemoglobin_g_l=140,
        last_whole_blood_on=date(2026, 12, 1),
    )
    assert result.reason_codes == ("whole_blood_interval_not_met",)
    assert result.reassess_on == date(2027, 2, 23)


def test_platelet_annual_limit() -> None:
    result = evaluate_eligibility(
        make_donor(),
        on=TODAY,
        haemoglobin_g_l=140,
        for_platelets=True,
        platelet_donations_last_year=24,
    )
    assert result.reason_codes == ("platelet_annual_limit_reached",)


def test_permanent_deferral_has_no_reassess_date() -> None:
    donor = make_donor(permanently_deferred=True, deferral_reason="recorded clinical reason")
    result = evaluate_eligibility(donor, on=TODAY, haemoglobin_g_l=140)
    assert not result.eligible
    assert result.reassess_on is None


def test_validate_donor_rejects_blank_and_future() -> None:
    with pytest.raises(ValidationError):
        validate_donor(make_donor(full_name="  "), today=TODAY)
    with pytest.raises(ValidationError):
        validate_donor(make_donor(date_of_birth=date(2027, 1, 1)), today=TODAY)
    with pytest.raises(ValidationError):
        validate_donor(make_donor(deferred_until=date(2027, 1, 1)), today=TODAY)
