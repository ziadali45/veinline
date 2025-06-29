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
    TrendDirection,
    classify_iron,
    deferral_recommendation,
    parse_ferritin,
    recommend_interval,
    risk_reasons,
    supplement_plan,
    thresholds_for,
    trend_analysis,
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


def result_on(result_id: str, value: str, on: date) -> FerritinResult:
    return make_result(result_id=result_id, ferritin_ng_ml=Fraction(value), assayed_on=on)


def test_trend_slope_and_projected_depletion_exact() -> None:
    results = [result_on("FER-3", "30", date(2026, 12, 20)),
               result_on("FER-1", "60", date(2026, 10, 21)),
               result_on("FER-2", "45", date(2026, 11, 20))]
    trend = trend_analysis(results, Sex.FEMALE)
    assert trend.slope_per_day == Fraction(-1, 2)
    assert trend.slope_per_30_days == Fraction(-15)
    assert trend.direction is TrendDirection.FALLING
    assert trend.days_to_deficient == Fraction(30)
    assert trend.projected_depletion_on == date(2027, 1, 19)
    assert trend.projected_value_on(date(2027, 1, 19)) == Fraction(15)
    assert trend.projected_value_on(date(2028, 1, 19)) == Fraction(0)  # floored


def test_trend_least_squares_non_linear_exact_fraction() -> None:
    results = [result_on("FER-1", "50", date(2026, 11, 20)),
               result_on("FER-2", "40", date(2026, 11, 30)),
               result_on("FER-3", "35", date(2026, 12, 20))]
    trend = trend_analysis(results, Sex.FEMALE)
    assert trend.slope_per_day == Fraction(-13, 28)
    assert trend.days_to_deficient == Fraction(560, 13)
    assert trend.projected_depletion_on == date(2027, 2, 2)  # ceil of 560/13 days


def test_trend_directions_and_insufficient_data() -> None:
    single = trend_analysis([result_on("FER-1", "80", TODAY)], Sex.MALE)
    assert single.direction is TrendDirection.INSUFFICIENT_DATA
    assert single.slope_per_day is None and single.projected_depletion_on is None
    same_day = trend_analysis([result_on("FER-1", "80", TODAY),
                               result_on("FER-2", "70", TODAY)], Sex.MALE)
    assert same_day.direction is TrendDirection.INSUFFICIENT_DATA
    stable = trend_analysis([result_on("FER-1", "80", date(2026, 11, 20)),
                             result_on("FER-2", "81", TODAY)], Sex.MALE)
    assert stable.direction is TrendDirection.STABLE
    rising = trend_analysis([result_on("FER-1", "20", date(2026, 11, 20)),
                             result_on("FER-2", "50", TODAY)], Sex.FEMALE)
    assert rising.direction is TrendDirection.RISING
    assert rising.projected_depletion_on is None
    deficient = trend_analysis([result_on("FER-1", "10", TODAY)], Sex.FEMALE)
    assert deficient.days_to_deficient == Fraction(0)
    assert deficient.projected_depletion_on == TODAY
    refused("no_ferritin_results", lambda: trend_analysis([], Sex.FEMALE))
    refused("mixed_donor_results", lambda: trend_analysis(
        [result_on("FER-1", "80", TODAY),
         make_result(result_id="FER-2", donor_id="D-2")], Sex.FEMALE))


def test_risk_reasons() -> None:
    falling = [result_on("FER-1", "60", date(2026, 10, 21)),
               result_on("FER-2", "45", date(2026, 11, 20)),
               result_on("FER-3", "30", date(2026, 12, 20))]
    trend = trend_analysis(falling, Sex.FEMALE)
    assert risk_reasons(falling[-1], Sex.FEMALE, trend, 0) == (
        "projected_depletion_within_180_days",)
    low = result_on("FER-9", "40", TODAY)
    assert risk_reasons(low, Sex.FEMALE, None, 3) == ("frequent_donor_low_adequate",)
    assert risk_reasons(low, Sex.FEMALE, None, 2) == ()
    assert risk_reasons(make_result(), Sex.FEMALE, None, 0) == ("ferritin_deficient",)
    high = result_on("FER-8", "200", TODAY)
    assert risk_reasons(high, Sex.FEMALE, None, 6) == ()


def test_no_supplement_advice_and_future_advice_refused() -> None:
    none_advice = IronSupplementAdvice("ADV-9", "D-1", TODAY,
                                       SupplementPreparation.NONE, 0, 0, 0, "nurse-1")
    stored = validate_advice(none_advice, today=TODAY)
    assert stored.ends_on is None and stored.preparation is SupplementPreparation.NONE
    refused("duration_without_advice", lambda: validate_advice(
        IronSupplementAdvice("ADV-10", "D-1", TODAY, SupplementPreparation.NONE,
                             0, 0, 30, "nurse-1"), today=TODAY))
    refused("future_advised_on", lambda: validate_advice(
        IronSupplementAdvice("ADV-11", "D-1", date(2026, 12, 25),
                             SupplementPreparation.DIETARY_ONLY, 0, 0, 30, "nurse-1"),
        today=TODAY))
    refused("duration_days_out_of_range", lambda: validate_advice(
        IronSupplementAdvice("ADV-12", "D-1", TODAY, SupplementPreparation.DIETARY_ONLY,
                             0, 0, 366, "nurse-1"), today=TODAY))


def test_single_result_trend_projects_nothing() -> None:
    trend = trend_analysis([result_on("FER-7", "80", TODAY)], Sex.FEMALE)
    assert trend.slope_per_30_days is None
    assert trend.projected_value_on(date(2027, 6, 1)) is None
    assert trend.days_to_deficient is None and trend.latest_ng_ml == Fraction(80)
