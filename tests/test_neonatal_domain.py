"""Exact neonatal volumes, patient validation, and order rules."""

from __future__ import annotations

from datetime import date, datetime, timezone
from fractions import Fraction

import pytest

from conftest import NOW, refused
from neonatal_helpers import BABY, STRICT
from veinline import neonatal as neo
from veinline.blood import BloodGroup, ComponentType

RC, PLASMA, PLT, CRYO = (ComponentType.RED_CELLS, ComponentType.PLASMA,
                         ComponentType.PLATELETS, ComponentType.CRYOPRECIPITATE)


@pytest.mark.parametrize(("component", "grams", "exact", "dose"), [
    (RC, 2500, Fraction(75, 2), 38), (PLASMA, 2500, Fraction(25), 25),
    (PLT, 1200, Fraction(12), 12), (CRYO, 3400, Fraction(17), 17),
    (ComponentType.WHOLE_BLOOD, 900, Fraction(9), 9), (RC, 333, Fraction(999, 200), 5),
])
def test_dose_volume_is_exact(component: ComponentType, grams: int, exact: Fraction,
                              dose: int) -> None:
    result = neo.dose_volume(component, grams)
    assert (result.exact_ml, result.dose_ml) == (exact, dose)


@pytest.mark.parametrize(("text", "grams"), [("2.5", 2500), ("0.9", 900), ("12", 12000)])
def test_parse_weight_kg(text: str, grams: int) -> None:
    assert neo.parse_weight_kg(text) == grams


@pytest.mark.parametrize("text", ["2.5005", "heavy", "0.1", "101", "nan", "inf"])
def test_parse_weight_kg_refuses_inexact_or_implausible(text: str) -> None:
    code = "weight_grams_out_of_range" if text in ("0.1", "101") else "bad_weight"
    refused(code, lambda: neo.parse_weight_kg(text))


def test_exchange_volume_exact() -> None:
    term = neo.exchange_volume(2500)
    assert term.blood_volume_ml == Fraction(425, 2)
    assert (term.exact_ml, term.exchange_ml) == (Fraction(425), 425)
    preterm = neo.exchange_volume(1200, blood_volume_ml_per_kg=95,
                              exchange_volumes=Fraction(3, 2))
    assert preterm.exact_ml == Fraction(171) and preterm.exchange_ml == 171
    refused("blood_volume_ml_per_kg_out_of_range",
            lambda: neo.exchange_volume(2500, blood_volume_ml_per_kg=69))
    refused("exchange_volumes_out_of_range",
            lambda: neo.exchange_volume(2500, exchange_volumes=Fraction(7, 2)))


def test_patient_validation_and_age_band() -> None:
    assert neo.validate_patient(BABY).patient_ref == "BABY-1"
    assert neo.age_band(BABY, date(2027, 1, 17)) == "neonate"  # exactly 28 days
    assert neo.age_band(BABY, date(2027, 1, 18)) == "infant"
    older = neo.NeonatalPatient("KID-1", BloodGroup.A_POS, date(2020, 2, 29), 20000, NOW, "n-1")
    assert neo.age_band(older, NOW.date()) == "child"
    refused("before_date_of_birth", lambda: neo.age_band(BABY, date(2026, 12, 19)))
    for patient, code in [
            (neo.NeonatalPatient("B 1", BloodGroup.O_NEG, date(2026, 1, 1), 900, NOW, "n"),
             "invalid_patient_ref"),
            (neo.NeonatalPatient("B-2", BloodGroup.O_NEG, date(2027, 1, 1), 900, NOW, "n"),
             "date_of_birth_in_future"),
            (neo.NeonatalPatient("B-3", BloodGroup.O_NEG, date(2008, 12, 24), 60000, NOW, "n"),
             "patient_adult"),
            (neo.NeonatalPatient("B-4", BloodGroup.O_NEG, date(2026, 1, 1), 299, NOW, "n"),
             "weight_grams_out_of_range")]:
        refused(code, lambda patient=patient: neo.validate_patient(patient))


def test_requirements_validation() -> None:
    assert neo.validate_requirements(neo.NeonatalRequirements(required_antigens=(" K ",)), RC
                                 ).required_antigens == ("K",)
    refused("irradiation_not_applicable",
            lambda: neo.validate_requirements(neo.NeonatalRequirements(irradiated=True), PLASMA))
    refused("max_age_days_out_of_range",
            lambda: neo.validate_requirements(neo.NeonatalRequirements(max_age_days=8), PLT))
    refused("unknown_antigen",
            lambda: neo.validate_requirements(
                neo.NeonatalRequirements(required_antigens=("Zz",)), RC))


def test_neonatal_order_rules() -> None:
    order = neo.validate_neonatal_order(BABY, RC, STRICT, at=NOW, aliquot_count=4)
    assert (order.aliquot_ml, order.age_days, order.band) == (38, 4, "neonate")
    for requirements, code in [
            (neo.NeonatalRequirements(cmv_negative=True, max_age_days=7),
             "neonatal_irradiation_required"),
            (neo.NeonatalRequirements(irradiated=True, max_age_days=7), "neonatal_cmv_required"),
            (neo.NeonatalRequirements(irradiated=True, cmv_negative=True),
             "neonatal_fresh_unit_required"),
            (neo.NeonatalRequirements(irradiated=True, cmv_negative=True, max_age_days=8),
             "neonatal_fresh_unit_required")]:
        refused(code, lambda r=requirements: neo.validate_neonatal_order(BABY, RC, r, at=NOW))
    # Plasma is not cellular: no irradiation/CMV/fresh mandate for a neonate.
    plasma = neo.validate_neonatal_order(BABY, PLASMA, neo.NeonatalRequirements(), at=NOW)
    assert plasma.aliquot_ml == 25
    refused("aliquot_over_weight_ceiling",
            lambda: neo.validate_neonatal_order(BABY, RC, STRICT, at=NOW, requested_ml=51))
    assert neo.validate_neonatal_order(BABY, RC, STRICT, at=NOW, requested_ml=50).aliquot_ml == 50
    refused("aliquot_under_volume",
            lambda: neo.validate_neonatal_order(BABY, RC, STRICT, at=NOW, requested_ml=4))
    refused("aliquot_count_out_of_range",
            lambda: neo.validate_neonatal_order(BABY, RC, STRICT, at=NOW, aliquot_count=9))
    later = datetime(2027, 2, 1, tzinfo=timezone.utc)  # infant: strict rules relax
    relaxed = neo.validate_neonatal_order(BABY, RC, neo.NeonatalRequirements(), at=later)
    assert relaxed.band == "infant"


def test_leap_day_birthday_turns_adult_on_feb_28() -> None:
    leap_born = neo.NeonatalPatient("LEAP-1", BloodGroup.O_NEG, date(2008, 2, 29),
                                    60000, datetime(2026, 2, 27, 9, tzinfo=timezone.utc),
                                    "nurse-9")
    assert neo.validate_patient(leap_born).patient_ref == "LEAP-1"  # still 17
    adult = neo.NeonatalPatient("LEAP-1", BloodGroup.O_NEG, date(2008, 2, 29),
                                60000, datetime(2026, 2, 28, 9, tzinfo=timezone.utc),
                                "nurse-9")
    refused("patient_adult", lambda: neo.validate_patient(adult))
    assert neo.age_band(leap_born, date(2026, 2, 27)) == "child"
