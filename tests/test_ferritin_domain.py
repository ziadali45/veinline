"""Ferritin classification boundaries are exact, per sex."""

from datetime import date
from fractions import Fraction

import pytest

from conftest import refused
from veinline.donors import Sex
from veinline.ferritin import (
    FerritinResult,
    IronStatus,
    IronSupplementAdvice,
    SupplementPreparation,
    classify_iron,
    deferral_recommendation,
    parse_ferritin,
    recommend_interval,
    supplement_plan,
    thresholds_for,
    validate_advice,
    validate_result,
)

TODAY = date(2026, 12, 24)


@pytest.mark.parametrize(("sex", "value", "status"), [
    (Sex.FEMALE, "14.99", IronStatus.DEFICIENT), (Sex.FEMALE, "15", IronStatus.BORDERLINE),
    (Sex.FEMALE, "29.99", IronStatus.BORDERLINE), (Sex.FEMALE, "30", IronStatus.ADEQUATE),
    (Sex.FEMALE, "150", IronStatus.ADEQUATE), (Sex.FEMALE, "150.01", IronStatus.HIGH),
    (Sex.MALE, "14.99", IronStatus.DEFICIENT), (Sex.MALE, "15", IronStatus.BORDERLINE),
    (Sex.MALE, "49.99", IronStatus.BORDERLINE), (Sex.MALE, "50", IronStatus.ADEQUATE),
    (Sex.MALE, "300", IronStatus.ADEQUATE), (Sex.MALE, "300.01", IronStatus.HIGH),
    # Unspecified takes the wider borderline band, lower high line.
    (Sex.UNSPECIFIED, "49.99", IronStatus.BORDERLINE),
    (Sex.UNSPECIFIED, "50", IronStatus.ADEQUATE),
    (Sex.UNSPECIFIED, "150.01", IronStatus.HIGH),
    # The same value reads differently by sex: 40 is adequate for a
    # female donor, still borderline for a male donor.
    (Sex.FEMALE, "40", IronStatus.ADEQUATE), (Sex.MALE, "40", IronStatus.BORDERLINE),
])
def test_classification_boundaries(sex: Sex, value: str, status: IronStatus) -> None:
    assert classify_iron(Fraction(value), sex) is status


def test_thresholds_and_at_risk() -> None:
    assert thresholds_for(Sex.MALE).adequate_from == Fraction(50)
    assert IronStatus.DEFICIENT.at_risk and IronStatus.BORDERLINE.at_risk
    assert not IronStatus.ADEQUATE.at_risk and not IronStatus.HIGH.at_risk


def test_parse_ferritin_is_exact() -> None:
    assert parse_ferritin("12.5") == Fraction(25, 2)
    assert parse_ferritin(" 30 ") == Fraction(30)
    for bad, code in [("abc", "bad_ferritin"), ("0", "implausible_ferritin"),
                      ("-3", "implausible_ferritin"), ("2000.01", "implausible_ferritin")]:
        refused(code, lambda bad=bad: parse_ferritin(bad))


def make_result(**overrides: object) -> FerritinResult:
    fields: dict[str, object] = {
        "result_id": "FER-1", "donor_id": "D-1", "ferritin_ng_ml": Fraction(25, 2),
        "assayed_on": date(2026, 12, 20), "assay": "immunoassay", "recorded_by": "nurse-1",
    }
    fields.update(overrides)
    return FerritinResult(**fields)  # type: ignore[arg-type]


def test_validate_result_normalises_and_refuses() -> None:
    stored = validate_result(make_result(assay=" immunoassay ", notes=" low "), today=TODAY)
    assert stored.assay == "immunoassay" and stored.notes == "low"
    assert stored.status(Sex.FEMALE) is IronStatus.DEFICIENT
    refused("future_assayed_on",
            lambda: validate_result(make_result(assayed_on=date(2026, 12, 25)), today=TODAY))
    refused("ferritin_not_exact",
            lambda: validate_result(make_result(ferritin_ng_ml=12.5), today=TODAY))
    refused("blank_assay", lambda: validate_result(make_result(assay=" "), today=TODAY))


def test_interval_recommendation_by_status_and_frequency() -> None:
    deficient = recommend_interval(Fraction(10), Sex.FEMALE, donations_last_year=0,
                                   last_donation_on=date(2026, 12, 1))
    assert (deficient.recommended_interval_days, deficient.extra_days) == (168, 84)
    assert deficient.earliest_next_on == date(2027, 5, 18)
    borderline = recommend_interval(Fraction(20), Sex.FEMALE, donations_last_year=3)
    assert borderline.recommended_interval_days == 84 + 42 + 14
    assert borderline.reason_codes == ("ferritin_borderline", "frequent_donor")
    low = recommend_interval(Fraction(40), Sex.FEMALE, donations_last_year=4)
    assert low.recommended_interval_days == 84 + 28 + 28
    assert "low_adequate_ferritin" in low.reason_codes
    fine = recommend_interval(Fraction(80), Sex.FEMALE, donations_last_year=1)
    assert fine.recommended_interval_days == 84 and fine.reason_codes == ()
    capped = recommend_interval(Fraction(5), Sex.MALE, donations_last_year=6,
                                base_interval_days=168)
    assert capped.recommended_interval_days == 224
    assert capped.reason_codes[-1] == "interval_capped"
    refused("donations_last_year_out_of_range",
            lambda: recommend_interval(Fraction(80), Sex.MALE, donations_last_year=-1))


def test_deferral_recommendation_only_when_deficient() -> None:
    deficient = deferral_recommendation(make_result(), Sex.FEMALE)
    assert deficient.recommended and deficient.deferred_until == date(2027, 3, 20)
    assert deficient.recheck_on == deficient.deferred_until
    for value, recheck in [("20", date(2027, 3, 14)), ("80", date(2027, 12, 20)),
                           ("200", date(2027, 3, 20))]:
        outcome = deferral_recommendation(
            make_result(ferritin_ng_ml=Fraction(value)), Sex.FEMALE)
        assert not outcome.recommended and outcome.deferred_until is None
        assert outcome.recheck_on == recheck


def test_supplement_plans_and_advice_validation() -> None:
    assert supplement_plan(IronStatus.DEFICIENT).doses_per_week == 7
    assert supplement_plan(IronStatus.BORDERLINE).duration_days == 60
    assert supplement_plan(IronStatus.HIGH).preparation is SupplementPreparation.NONE
    advice = IronSupplementAdvice("ADV-1", "D-1", TODAY,
                                  SupplementPreparation.FERROUS_SULFATE, 65, 3, 60,
                                  "nurse-1", based_on_result_id="FER-1")
    stored = validate_advice(advice, today=TODAY)
    assert stored.ends_on == date(2027, 2, 21)
    dietary = IronSupplementAdvice("ADV-2", "D-1", TODAY,
                                   SupplementPreparation.DIETARY_ONLY, 0, 0, 90, "nurse-1")
    assert validate_advice(dietary, today=TODAY).ends_on == date(2027, 3, 23)
    refused("dose_without_preparation",
            lambda: validate_advice(
                IronSupplementAdvice("ADV-3", "D-1", TODAY,
                                     SupplementPreparation.NONE, 65, 7, 90, "nurse-1"),
                today=TODAY))
    refused("elemental_iron_mg_out_of_range",
            lambda: validate_advice(
                IronSupplementAdvice("ADV-4", "D-1", TODAY,
                                     SupplementPreparation.FERROUS_GLUCONATE, 5, 7, 90,
                                     "nurse-1"), today=TODAY))
