"""Exact therapeutic volumes: plasma, red-cell, depletion, replacement."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest

from conftest import refused
from therapeutic_helpers import PATIENT, make_patient
from veinline import therapeutic as th

PLASMA, RBC, PLATELET, LEUKO, PHOTO = (
    th.TherapeuticProcedure.PLASMA_EXCHANGE, th.TherapeuticProcedure.RED_CELL_EXCHANGE,
    th.TherapeuticProcedure.PLATELET_DEPLETION, th.TherapeuticProcedure.LEUKODEPLETION,
    th.TherapeuticProcedure.PHOTOPHERESIS)


@pytest.mark.parametrize(("grams", "hct", "blood", "plasma", "red"), [
    (70_000, Fraction(2, 5), Fraction(4900), Fraction(2940), Fraction(1960)),
    (55_000, Fraction(7, 20), Fraction(3850), Fraction(5005, 2), Fraction(2695, 2)),
    (90_000, Fraction(9, 20), Fraction(6300), Fraction(3465), Fraction(2835)),
    (12_500, Fraction(3, 10), Fraction(875), Fraction(1225, 2), Fraction(525, 2)),
])
def test_patient_volumes_are_exact(grams: int, hct: Fraction, blood: Fraction,
                                   plasma: Fraction, red: Fraction) -> None:
    patient = make_patient(weight_grams=grams, haematocrit=hct)
    assert patient.total_blood_volume_ml == blood
    assert patient.plasma_volume_ml == plasma
    assert patient.red_cell_volume_ml == red
    assert plasma + red == blood


@pytest.mark.parametrize(("text", "grams"), [("70", 70_000), ("70.5", 70_500), ("5", 5_000)])
def test_parse_weight_kg(text: str, grams: int) -> None:
    assert th.parse_weight_kg(text) == grams


@pytest.mark.parametrize("text", ["70.0005", "heavy", "4.9", "301", "nan", "inf"])
def test_parse_weight_kg_refuses(text: str) -> None:
    code = "weight_grams_out_of_range" if text in ("4.9", "301") else "bad_weight"
    refused(code, lambda: th.parse_weight_kg(text))


def test_parse_haematocrit_and_fraction() -> None:
    assert th.parse_haematocrit("0.42") == Fraction(21, 50)
    assert th.parse_haematocrit("0.4") == Fraction(2, 5)
    assert th.parse_fraction("3/2", "plasma_volumes") == Fraction(3, 2)
    assert th.parse_fraction("1.5", "plasma_volumes") == Fraction(3, 2)
    for text, code in [("42", "haematocrit_out_of_range"), ("0.09", "haematocrit_out_of_range"),
                       ("0.71", "haematocrit_out_of_range"), ("high", "bad_haematocrit")]:
        refused(code, lambda text=text: th.parse_haematocrit(text))
    refused("bad_plasma_volumes", lambda: th.parse_fraction("lots", "plasma_volumes"))
    refused("bad_plasma_volumes", lambda: th.parse_fraction("1/0", "plasma_volumes"))


def test_validate_patient_refusals() -> None:
    assert th.validate_patient(PATIENT) == PATIENT
    for changes, code in [({"patient_ref": "TP 1"}, "invalid_patient_ref"),
                          ({"weight_grams": 4_999}, "weight_grams_out_of_range"),
                          ({"haematocrit": Fraction(3, 4)}, "haematocrit_out_of_range"),
                          ({"registered_by": " "}, "blank_registered_by")]:
        refused(code, lambda changes=changes: th.validate_patient(make_patient(**changes)))


@pytest.mark.parametrize(("volumes", "exact", "target"), [
    (Fraction(1), Fraction(2940), 2940), (Fraction(3, 2), Fraction(4410), 4410),
    (Fraction(1, 2), Fraction(1470), 1470), (Fraction(2), Fraction(5880), 5880),
])
def test_plasma_exchange_is_plasma_volume_multiple(volumes: Fraction, exact: Fraction,
                                                   target: int) -> None:
    plan = th.prescribe(PATIENT, PLASMA, plasma_volumes=volumes)
    assert (plan.exact_ml, plan.target_ml) == (exact, target)
    assert plan.decimal_ml == Decimal(target) and plan.fraction_remaining is None


def test_plasma_exchange_rounds_up_never_down() -> None:
    # 55 kg, hct 0.35: plasma 2502.5 ml, so 1.0 volumes draws 2503.
    patient = make_patient(weight_grams=55_000, haematocrit=Fraction(7, 20))
    plan = th.prescribe(patient, PLASMA)
    assert plan.exact_ml == Fraction(5005, 2) and plan.target_ml == 2503


@pytest.mark.parametrize(("remaining", "decimal_ml", "target"), [
    (Fraction(3, 10), "2359.786696", 2360), (Fraction(1, 2), "1358.568474", 1359),
    (Fraction(1, 10), "4513.066782", 4514),
])
def test_red_cell_exchange_from_fraction_remaining(remaining: Fraction, decimal_ml: str,
                                                   target: int) -> None:
    plan = th.prescribe(PATIENT, RBC, fraction_remaining=remaining)
    assert plan.exact_ml is None and plan.fraction_remaining == remaining
    assert plan.decimal_ml.quantize(Decimal("0.000001")) == Decimal(decimal_ml)
    assert plan.target_ml == target


def test_fraction_remaining_after_exchange() -> None:
    # Exchanging one whole red-cell volume leaves e^-1 of patient cells.
    left = th.fraction_remaining_after(PATIENT, 1960)
    assert left.quantize(Decimal("0.000001")) == Decimal("0.367879")
    assert th.fraction_remaining_after(PATIENT, 0) == 1
    # The prescribed 2360 ml for a 0.30 target lands just under it.
    assert th.fraction_remaining_after(PATIENT, 2360) < Decimal("0.3")
    assert th.fraction_remaining_after(PATIENT, 2359) > Decimal("0.3")
    refused("rbc_exchanged_ml_out_of_range",
            lambda: th.fraction_remaining_after(PATIENT, -1))


@pytest.mark.parametrize(("procedure", "target"), [(PLATELET, 7350), (LEUKO, 9800),
                                                   (PHOTO, 7350)])
def test_depletion_defaults_process_blood_volume_multiples(
        procedure: th.TherapeuticProcedure, target: int) -> None:
    plan = th.prescribe(PATIENT, procedure)
    assert plan.exact_ml == target and plan.target_ml == target
    assert th.prescribe(PATIENT, procedure, blood_volumes=Fraction(1)).target_ml == 4900


def test_prescribe_refuses_implausible_multiples() -> None:
    refused("plasma_volumes_out_of_range",
            lambda: th.prescribe(PATIENT, PLASMA, plasma_volumes=Fraction(5, 2)))
    refused("fraction_remaining_out_of_range",
            lambda: th.prescribe(PATIENT, RBC, fraction_remaining=Fraction(1)))
    refused("blood_volumes_out_of_range",
            lambda: th.prescribe(PATIENT, LEUKO, blood_volumes=Fraction(7, 2)))


@pytest.mark.parametrize(("procedure", "kind", "ml", "units", "supplied"), [
    (PLASMA, th.ReplacementKind.ALBUMIN, 2940, 6, 3000),
    (PLASMA, th.ReplacementKind.PLASMA, 2940, 12, 3000),
    (PLASMA, th.ReplacementKind.ALBUMIN, 4410, 9, 4500),
    (RBC, th.ReplacementKind.RED_CELLS, 2360, 14, 2520),
    (LEUKO, th.ReplacementKind.NONE, 9800, 0, 0),
    (PHOTO, th.ReplacementKind.NONE, 7350, 0, 0),
])
def test_replacement_units_round_up(procedure: th.TherapeuticProcedure,
                                    kind: th.ReplacementKind, ml: int, units: int,
                                    supplied: int) -> None:
    need = th.replacement_requirement(procedure, kind, ml)
    assert (need.units, need.supplied_ml, need.surplus_ml) == (units, supplied, supplied - ml)


def test_replacement_rules_and_defaults() -> None:
    assert th.default_replacement(PLASMA) is th.ReplacementKind.ALBUMIN
    assert th.default_replacement(RBC) is th.ReplacementKind.RED_CELLS
    assert th.default_replacement(PLATELET) is th.ReplacementKind.NONE
    assert PLASMA.volume_basis == "plasma removed"
    assert RBC.volume_basis == "donor red cells exchanged"
    refused("replacement_not_applicable",
            lambda: th.replacement_requirement(PLASMA, th.ReplacementKind.RED_CELLS, 2940))
    refused("replacement_not_applicable",
            lambda: th.replacement_requirement(LEUKO, th.ReplacementKind.ALBUMIN, 9800))
    refused("exchange_ml_out_of_range",
            lambda: th.replacement_requirement(PLASMA, th.ReplacementKind.ALBUMIN, 0))
