"""PBM domain: exact anaemia thresholds, targets, and iron plans."""

from datetime import date
from fractions import Fraction

import pytest

from conftest import TODAY, refused
from pbm_helpers import make_screening
from veinline import pbm
from veinline.donors import Sex

F, M, U = Sex.FEMALE, Sex.MALE, Sex.UNSPECIFIED
NONE, MILD = pbm.AnaemiaSeverity.NONE, pbm.AnaemiaSeverity.MILD
MOD, SEV = pbm.AnaemiaSeverity.MODERATE, pbm.AnaemiaSeverity.SEVERE


@pytest.mark.parametrize(("hb", "sex", "expected"), [
    ("7.9", F, SEV), ("8", F, MOD), ("10.9", F, MOD), ("11", F, MILD),
    ("11.9", F, MILD), ("12", F, NONE), ("11.9", M, MOD), ("12", M, MILD),
    ("12.9", M, MILD), ("13", M, NONE), ("12.5", U, MILD), ("13", U, NONE),
])
def test_anaemia_thresholds_exact(hb: str, sex: Sex, expected: pbm.AnaemiaSeverity) -> None:
    assert pbm.classify_anaemia(Fraction(hb), sex) is expected


def test_parse_hb_exact_and_implausible() -> None:
    assert pbm.parse_hb("11.5") == Fraction(23, 2)
    assert pbm.parse_hb("2") == 2 and pbm.parse_hb("22") == 22
    refused("implausible_haemoglobin", lambda: pbm.parse_hb("120"))  # g/L typed as g/dL
    refused("implausible_haemoglobin", lambda: pbm.parse_hb("1.9"))
    refused("bad_haemoglobin", lambda: pbm.parse_hb("eleven"))
    refused("haemoglobin_not_exact", lambda: pbm.require_plausible_hb(11.5))  # type: ignore[arg-type]


def test_procedure_targets_and_below_target() -> None:
    minor = make_screening(procedure=pbm.ProcedureCategory.MINOR,
                           haemoglobin_g_dl=Fraction(12))
    assert minor.target_hb_g_dl == 12 and minor.meets_target and not minor.anaemic
    cardiac = make_screening(procedure=pbm.ProcedureCategory.CARDIAC,
                             haemoglobin_g_dl=Fraction(13))
    assert cardiac.target_hb_g_dl == Fraction(27, 2) and not cardiac.meets_target
    below = make_screening(haemoglobin_g_dl=Fraction(25, 2), ferritin_ng_ml=Fraction(80))
    assert not below.anaemic and not below.meets_target and below.optimisation_needed
    assert make_screening(haemoglobin_g_dl=Fraction(13)).meets_target  # exact line meets


def test_iron_deficiency_boundary_and_unknown() -> None:
    assert make_screening(ferritin_ng_ml=Fraction("29.9")).iron_deficient is True
    assert make_screening(ferritin_ng_ml=Fraction(30)).iron_deficient is False
    assert make_screening(ferritin_ng_ml=None).iron_deficient is None


def test_validate_screening() -> None:
    stored = pbm.validate_screening(make_screening(screening_id=" SCR-1 ", notes=" hip "),
                                    today=TODAY)
    assert stored.screening_id == "SCR-1" and stored.notes == "hip"
    refused("future_screened_on", lambda: pbm.validate_screening(
        make_screening(screened_on=date(2026, 12, 25)), today=TODAY))
    refused("surgery_before_screening", lambda: pbm.validate_screening(
        make_screening(surgery_on=date(2026, 10, 31)), today=TODAY))
    refused("weight_grams_out_of_range", lambda: pbm.validate_screening(
        make_screening(weight_grams=20_000), today=TODAY))
    refused("implausible_ferritin", lambda: pbm.validate_screening(
        make_screening(ferritin_ng_ml=Fraction(3000)), today=TODAY))


def test_iron_none_measure_and_referrals() -> None:
    well = make_screening(haemoglobin_g_dl=Fraction(14), ferritin_ng_ml=Fraction(80))
    assert pbm.recommend_iron(well).action is pbm.IronAction.NONE
    unknown = pbm.recommend_iron(make_screening(ferritin_ng_ml=None))
    assert unknown.action is pbm.IronAction.MEASURE_FERRITIN
    assert unknown.reason_code == "ferritin_not_measured"
    replete = pbm.recommend_iron(make_screening(ferritin_ng_ml=Fraction(100)))
    assert replete.action is pbm.IronAction.REFERRAL
    assert replete.reason_code == "anaemia_without_iron_deficiency"
    severe = pbm.recommend_iron(make_screening(haemoglobin_g_dl=Fraction(15, 2)))
    assert severe.action is pbm.IronAction.REFERRAL
    assert severe.reason_code == "severe_anaemia_referral"


def test_iron_oral_when_time_allows() -> None:
    plan = pbm.recommend_iron(make_screening())  # 49 days to surgery
    assert (plan.action, plan.preparation, plan.dose_mg) == (
        pbm.IronAction.ORAL, "ferrous_sulfate", 65)
    assert (plan.doses_per_week, plan.duration_days) == (3, 42)
    stores = pbm.recommend_iron(make_screening(haemoglobin_g_dl=Fraction(14)))
    assert stores.action is pbm.IronAction.ORAL and stores.duration_days == 28
    boundary = make_screening(screened_on=date(2026, 12, 1), surgery_on=date(2026, 12, 29))
    assert boundary.days_to_surgery == 28
    assert pbm.recommend_iron(boundary).action is pbm.IronAction.ORAL


def test_iron_intravenous_dose_exact() -> None:
    soon = make_screening(haemoglobin_g_dl=Fraction(11), screened_on=date(2026, 12, 1),
                          surgery_on=date(2026, 12, 28))  # 27 days: too late for oral
    plan = pbm.recommend_iron(soon)
    assert plan.action is pbm.IronAction.INTRAVENOUS
    assert plan.reason_code == "insufficient_time_for_oral_iron"
    # Ganzoni: 70kg x (13-11) x 2.4 + 500 = 836 mg, rounded up to 900.
    assert plan.iron_deficit_mg == 836 and plan.dose_mg == 900
    low = pbm.recommend_iron(make_screening(haemoglobin_g_dl=Fraction(19, 2)))
    assert low.action is pbm.IronAction.INTRAVENOUS
    assert low.reason_code == "haemoglobin_below_10"
    intolerant = pbm.recommend_iron(make_screening(), oral_intolerant=True)
    assert intolerant.reason_code == "oral_intolerant"
    unweighed = pbm.recommend_iron(make_screening(weight_grams=None), oral_intolerant=True)
    assert unweighed.dose_mg == 1000 and unweighed.iron_deficit_mg is None
    capped = pbm.recommend_iron(make_screening(
        haemoglobin_g_dl=Fraction(17, 2), weight_grams=100_000), oral_intolerant=True)
    assert capped.iron_deficit_mg == 1580 and capped.dose_mg == 1000
