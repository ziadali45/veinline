"""PRT protocols: applicability, exact dose, volume and expiry rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from fractions import Fraction

import pytest

from conftest import refused
from pathogen_helpers import COLLECTED_AT, TREATED_AT, make_treatment, make_unit, plasma_unit
from veinline import pathogen
from veinline.blood import ComponentType
from veinline.components import ComponentStatus, DiscardReason

AMOTOSALEN = pathogen.PrtMethod.AMOTOSALEN_UVA
RIBOFLAVIN = pathogen.PrtMethod.RIBOFLAVIN_UV
METHYLENE_BLUE = pathogen.PrtMethod.METHYLENE_BLUE


@pytest.mark.parametrize(("component", "methods"), [
    (ComponentType.PLATELETS, (AMOTOSALEN, RIBOFLAVIN)),
    (ComponentType.PLASMA, (AMOTOSALEN, RIBOFLAVIN, METHYLENE_BLUE)),
    (ComponentType.WHOLE_BLOOD, (RIBOFLAVIN,)),
    (ComponentType.RED_CELLS, ()),
    (ComponentType.CRYOPRECIPITATE, ()),
])
def test_applicable_methods_by_component(component: ComponentType,
                                         methods: tuple[pathogen.PrtMethod, ...]) -> None:
    assert pathogen.applicable_methods(component) == methods
    for method in pathogen.PrtMethod:
        assert (pathogen.protocol_for(method, component) is not None) == (method in methods)


def test_method_parse_spellings_and_refusal() -> None:
    assert pathogen.PrtMethod.parse("amotosalen-uva") is AMOTOSALEN
    assert pathogen.PrtMethod.parse(" methylene blue ") is METHYLENE_BLUE
    refused("unknown_method", lambda: pathogen.PrtMethod.parse("gamma"))


@pytest.mark.parametrize(("unit", "method", "dose", "energy", "unit_name"), [
    (make_unit(), AMOTOSALEN, Fraction(45), Fraction(3), "J/cm2"),
    (make_unit(), RIBOFLAVIN, Fraction(15), Fraction(156, 25), "J/mL"),
    (plasma_unit(volume_ml=400), AMOTOSALEN, Fraction(60), Fraction(3), "J/cm2"),
    (plasma_unit(), METHYLENE_BLUE, Fraction(7, 25), Fraction(180), "J/cm2"),
    (make_unit("DON-1-WB1", ComponentType.WHOLE_BLOOD), RIBOFLAVIN, Fraction(45, 2),
     Fraction(156, 25), "J/mL"),
])
def test_exact_dose_is_concentration_times_volume(
        unit: object, method: pathogen.PrtMethod, dose: Fraction, energy: Fraction,
        unit_name: str) -> None:
    treatment = make_treatment(unit, method)  # type: ignore[arg-type]
    assert treatment.dose_umol == dose
    assert (treatment.energy_dose, treatment.energy_unit) == (energy, unit_name)


@pytest.mark.parametrize("volume", [254, 326])
def test_platelet_volume_band_edges_refused(volume: int) -> None:
    unit = make_unit(volume_ml=volume)
    assessment = pathogen.assess_treatment(unit, AMOTOSALEN, volume, TREATED_AT)
    assert assessment.reason_codes == ("volume_out_of_range",)
    refused("volume_out_of_range", lambda: make_treatment(unit))


@pytest.mark.parametrize("volume", [255, 325])
def test_platelet_volume_band_edges_accepted(volume: int) -> None:
    unit = make_unit(volume_ml=volume)
    assert pathogen.assess_treatment(unit, AMOTOSALEN, volume, TREATED_AT).eligible
    assert make_treatment(unit).dose_umol == Fraction(150 * volume, 1000)


def test_treatment_volume_must_match_the_unit() -> None:
    assessment = pathogen.assess_treatment(make_unit(), AMOTOSALEN, 290, TREATED_AT)
    assert assessment.reason_codes == ("volume_mismatch",)


def test_inapplicable_method_refused() -> None:
    red_cells = make_unit("DON-1-RC1", ComponentType.RED_CELLS)
    assessment = pathogen.assess_treatment(red_cells, AMOTOSALEN, 280, TREATED_AT)
    assert assessment.reason_codes == ("method_not_applicable",)
    refused("method_not_applicable",
            lambda: pathogen.require_protocol(AMOTOSALEN, ComponentType.RED_CELLS))
    refused("method_not_applicable", lambda: make_treatment(red_cells))


@pytest.mark.parametrize(("overrides", "at", "code"), [
    ({"status": ComponentStatus.ISSUED}, TREATED_AT, "unit_not_treatable"),
    ({"status": ComponentStatus.DISCARDED, "discard_reason": None}, TREATED_AT,
     "unit_not_treatable"),
    ({}, COLLECTED_AT - timedelta(hours=1), "processing_before_creation"),
    ({}, COLLECTED_AT + timedelta(days=7), "component_expired"),
    ({"frozen_at": COLLECTED_AT + timedelta(hours=2)}, TREATED_AT, "unit_frozen"),
])
def test_treatment_eligibility_reasons(overrides: dict[str, object], at: object,
                                       code: str) -> None:
    if overrides.get("status") is ComponentStatus.DISCARDED:
        overrides = {**overrides, "discard_reason": DiscardReason.QUALITY_FAILURE}
    unit = make_unit(**overrides)
    assessment = pathogen.assess_treatment(unit, AMOTOSALEN, 300, at)  # type: ignore[arg-type]
    assert code in assessment.reason_codes
    assert not assessment.eligible


def test_available_and_thawed_units_may_be_treated() -> None:
    available = make_unit(status=ComponentStatus.AVAILABLE)
    assert pathogen.assess_treatment(available, AMOTOSALEN, 300, TREATED_AT).eligible
    thawed = plasma_unit(frozen_at=COLLECTED_AT + timedelta(hours=2),
                         thawed_at=TREATED_AT - timedelta(hours=1))
    assert pathogen.assess_treatment(thawed, METHYLENE_BLUE, 280, TREATED_AT).eligible


def test_platelet_expiry_capped_five_days_after_treatment() -> None:
    early = COLLECTED_AT + timedelta(days=1)
    treatment = pathogen.build_treatment(
        "PRT-1", make_unit(), AMOTOSALEN, volume_ml=300, illumination_minutes=Fraction(4),
        treated_at=early, treated_by="tech-1")
    assert treatment.expiry_before == COLLECTED_AT + timedelta(days=7)
    assert treatment.expiry_after == early + timedelta(days=5)
    # Treated on day four, the cap lands past the collection expiry
    # and the earlier collection expiry stands.
    assert make_treatment().expiry_after == COLLECTED_AT + timedelta(days=7)


def test_cap_never_extends_a_shorter_collection_expiry() -> None:
    early = COLLECTED_AT + timedelta(days=1)
    treatment = pathogen.build_treatment(
        "PRT-1", make_unit(), RIBOFLAVIN, volume_ml=300,
        illumination_minutes=Fraction(10), treated_at=early, treated_by="tech-1")
    assert treatment.expiry_after == COLLECTED_AT + timedelta(days=7)


def test_plasma_expiry_stands_and_methylene_blue_caps_a_day() -> None:
    frozen_after = make_treatment(plasma_unit(volume_ml=400), AMOTOSALEN)
    assert frozen_after.expiry_after == frozen_after.expiry_before
    methylene = make_treatment(plasma_unit(), METHYLENE_BLUE)
    assert methylene.expiry_after == TREATED_AT + timedelta(hours=24)
    whole_blood = make_treatment(make_unit("DON-1-WB1", ComponentType.WHOLE_BLOOD), RIBOFLAVIN)
    assert whole_blood.expiry_after == TREATED_AT + timedelta(hours=24)


@pytest.mark.parametrize("minutes", [Fraction(5, 2), Fraction(13, 2)])
def test_illumination_band_refused(minutes: Fraction) -> None:
    refused("illumination_out_of_range", lambda: pathogen.build_treatment(
        "PRT-1", make_unit(), AMOTOSALEN, volume_ml=300, illumination_minutes=minutes,
        treated_at=TREATED_AT, treated_by="tech-1"))


@pytest.mark.parametrize("minutes", [Fraction(3), Fraction(6)])
def test_illumination_band_edges_accepted(minutes: Fraction) -> None:
    treatment = pathogen.build_treatment(
        "PRT-1", make_unit(), AMOTOSALEN, volume_ml=300, illumination_minutes=minutes,
        treated_at=TREATED_AT, treated_by="tech-1")
    assert treatment.illumination_minutes == minutes


@pytest.mark.parametrize(("changes", "code"), [
    ({"unit_id": "OTHER-1"}, "treatment_unit_mismatch"),
    ({"component_type": ComponentType.PLASMA}, "treatment_unit_mismatch"),
    ({"volume_ml": 200}, "volume_out_of_range"),
    ({"dose_umol": Fraction(44)}, "dose_mismatch"),
    ({"energy_dose": Fraction(4)}, "energy_dose_mismatch"),
    ({"energy_unit": "J/mL"}, "energy_dose_mismatch"),
    ({"expiry_before": TREATED_AT}, "expiry_mismatch"),
    ({"expiry_after": TREATED_AT}, "expiry_mismatch"),
    ({"treatment_id": "bad id!"}, "invalid_treatment_id"),
    ({"treated_by": "  "}, "blank_treated_by"),
])
def test_tampered_treatment_records_refused(changes: dict[str, object], code: str) -> None:
    tampered = replace(make_treatment(), **changes)  # type: ignore[arg-type]
    refused(code, lambda: pathogen.validate_treatment(tampered, make_unit()))


def test_validate_treatment_cleans_text() -> None:
    cleaned = pathogen.validate_treatment(
        replace(make_treatment(), treated_by=" tech-1 ", notes=" batch A "), make_unit())
    assert (cleaned.treated_by, cleaned.notes) == ("tech-1", "batch A")


def test_parse_exact_fraction() -> None:
    assert pathogen.parse_exact_fraction("6.24", "energy") == Fraction(156, 25)
    assert pathogen.parse_exact_fraction("0.8", "haemolysis") == Fraction(4, 5)
    refused("invalid_energy", lambda: pathogen.parse_exact_fraction("six", "energy"))
    refused("invalid_energy", lambda: pathogen.parse_exact_fraction("1_0", "energy"))
