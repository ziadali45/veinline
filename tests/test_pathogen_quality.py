"""PRT efficacy, residual risk, quality verdicts, and release rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from fractions import Fraction

import pytest

from conftest import refused
from pathogen_helpers import CHECKED_AT, make_check, make_treatment, make_unit, plasma_unit
from veinline import pathogen
from veinline.blood import ComponentType
from veinline.components import ComponentStatus, DiscardReason

AMOTOSALEN = pathogen.PrtMethod.AMOTOSALEN_UVA
RIBOFLAVIN = pathogen.PrtMethod.RIBOFLAVIN_UV
METHYLENE_BLUE = pathogen.PrtMethod.METHYLENE_BLUE
ENVELOPED = pathogen.PathogenClass.ENVELOPED_VIRUS
SPORE = pathogen.PathogenClass.BACTERIAL_SPORE


def test_efficacy_table_is_complete_and_exact() -> None:
    for method in pathogen.PrtMethod:
        assert set(pathogen.EFFICACY[method]) == set(pathogen.PathogenClass)
        for pathogen_class in pathogen.PathogenClass:
            reduction = pathogen.log_reduction(method, pathogen_class)
            assert reduction.denominator == 1
            assert pathogen.survival_fraction(method, pathogen_class) == \
                Fraction(1, 10 ** int(reduction))


@pytest.mark.parametrize(("method", "pathogen_class", "reduction"), [
    (AMOTOSALEN, ENVELOPED, 6),
    (AMOTOSALEN, pathogen.PathogenClass.NON_ENVELOPED_VIRUS, 2),
    (RIBOFLAVIN, pathogen.PathogenClass.GRAM_NEGATIVE_BACTERIA, 4),
    (METHYLENE_BLUE, pathogen.PathogenClass.GRAM_NEGATIVE_BACTERIA, 2),
    (METHYLENE_BLUE, SPORE, 0),
    (RIBOFLAVIN, SPORE, 1),
])
def test_known_efficacy_values(method: pathogen.PrtMethod,
                               pathogen_class: pathogen.PathogenClass,
                               reduction: int) -> None:
    assert pathogen.log_reduction(method, pathogen_class) == Fraction(reduction)


def test_residual_load_and_expected_survivors_are_exact() -> None:
    assert pathogen.residual_log10(AMOTOSALEN, ENVELOPED, Fraction(9, 2)) == Fraction(-3, 2)
    assert pathogen.expected_survivors(AMOTOSALEN, ENVELOPED, 2_000_000) == Fraction(2)
    assert pathogen.expected_survivors(METHYLENE_BLUE, SPORE, 7) == Fraction(7)
    assert pathogen.expected_survivors(RIBOFLAVIN, ENVELOPED, 0) == Fraction(0)
    refused("initial_load_out_of_range",
            lambda: pathogen.residual_log10(AMOTOSALEN, ENVELOPED, Fraction(-1)))
    refused("initial_load_out_of_range",
            lambda: pathogen.expected_survivors(AMOTOSALEN, ENVELOPED, -1))


@pytest.mark.parametrize(("initial", "risk"), [
    (Fraction(3), pathogen.ResidualRisk.NEGLIGIBLE),
    (Fraction(7, 2), pathogen.ResidualRisk.LOW),
    (Fraction(6), pathogen.ResidualRisk.LOW),
    (Fraction(8), pathogen.ResidualRisk.MODERATE),
    (Fraction(17, 2), pathogen.ResidualRisk.HIGH),
])
def test_residual_risk_bands(initial: Fraction, risk: pathogen.ResidualRisk) -> None:
    assert pathogen.residual_risk(AMOTOSALEN, ENVELOPED, initial) is risk


def test_yield_loss_percent_is_exact() -> None:
    check = make_check()
    assert check.yield_loss_percent == Fraction(10)
    awkward = make_check(pre_platelet_yield=Fraction(333), post_platelet_yield=Fraction(300))
    assert awkward.yield_loss_percent == Fraction(1100, 111)
    assert make_check(pre_platelet_yield=None, post_platelet_yield=None,
                      haemolysis_percent=Fraction(1, 2)).yield_loss_percent is None


@pytest.mark.parametrize(("changes", "component", "code"), [
    ({"post_platelet_yield": None}, ComponentType.PLATELETS, "yield_pair_incomplete"),
    ({"pre_platelet_yield": None, "post_platelet_yield": None,
      "haemolysis_percent": Fraction(1, 2)}, ComponentType.PLATELETS, "yield_pair_incomplete"),
    ({"pre_platelet_yield": Fraction(0)}, ComponentType.PLATELETS, "yield_out_of_range"),
    ({"post_platelet_yield": Fraction(-1)}, ComponentType.PLATELETS, "yield_out_of_range"),
    ({}, ComponentType.PLASMA, "yield_not_applicable"),
    ({"pre_platelet_yield": None, "post_platelet_yield": None},
     ComponentType.PLASMA, "haemolysis_required"),
    ({"pre_platelet_yield": None, "post_platelet_yield": None,
      "haemolysis_percent": Fraction(101)}, ComponentType.PLASMA, "haemolysis_out_of_range"),
    ({"pre_platelet_yield": None, "post_platelet_yield": None,
      "haemolysis_percent": Fraction(-1, 10)}, ComponentType.PLASMA, "haemolysis_out_of_range"),
    ({"check_id": "bad id!"}, ComponentType.PLATELETS, "invalid_check_id"),
    ({"checked_by": " "}, ComponentType.PLATELETS, "blank_checked_by"),
])
def test_quality_check_validation(changes: dict[str, object], component: ComponentType,
                                  code: str) -> None:
    check = replace(make_check(), **changes)  # type: ignore[arg-type]
    refused(code, lambda: pathogen.validate_quality_check(check, component))


def test_quality_check_component_shapes_accepted() -> None:
    platelet = pathogen.validate_quality_check(make_check(), ComponentType.PLATELETS)
    assert platelet.checked_by == "tech-2"
    plasma = make_check(pre_platelet_yield=None, post_platelet_yield=None,
                        haemolysis_percent=Fraction(3, 10), notes=" clear ")
    cleaned = pathogen.validate_quality_check(plasma, ComponentType.PLASMA)
    assert cleaned.notes == "clear"
    whole_blood = make_check(haemolysis_percent=Fraction(1, 2))
    assert pathogen.validate_quality_check(whole_blood, ComponentType.WHOLE_BLOOD)


@pytest.mark.parametrize(("changes", "reasons"), [
    ({}, ()),
    ({"post_platelet_yield": Fraction(272)}, ()),  # exactly 15% loss still passes
    ({"post_platelet_yield": Fraction(271)}, ("platelet_yield_loss_excessive",)),
    ({"pre_platelet_yield": Fraction(260), "post_platelet_yield": Fraction(239)},
     ("platelet_yield_below_minimum",)),
    ({"pre_platelet_yield": Fraction(260), "post_platelet_yield": Fraction(240)}, ()),
    ({"haemolysis_percent": Fraction(79, 100)}, ()),
    ({"haemolysis_percent": Fraction(4, 5)}, ("haemolysis_excessive",)),
    ({"post_platelet_yield": Fraction(200), "haemolysis_percent": Fraction(1)},
     ("platelet_yield_loss_excessive", "platelet_yield_below_minimum", "haemolysis_excessive")),
])
def test_quality_verdict_limits(changes: dict[str, object],
                                reasons: tuple[str, ...]) -> None:
    verdict = pathogen.evaluate_quality_check(replace(make_check(), **changes))  # type: ignore[arg-type]
    assert verdict.reason_codes == reasons
    assert verdict.passed == (not reasons)


def test_release_needs_treatment_and_passing_check() -> None:
    unit, treatment = make_unit(), make_treatment()
    untreated = pathogen.assess_release(unit, None, None, CHECKED_AT)
    assert untreated.reason_codes == ("no_treatment",)
    assert untreated.verdict is None
    unchecked = pathogen.assess_release(unit, treatment, None, CHECKED_AT)
    assert unchecked.reason_codes == ("quality_check_missing",)
    failed = pathogen.assess_release(
        unit, treatment, make_check(post_platelet_yield=Fraction(200)), CHECKED_AT)
    assert failed.reason_codes == ("quality_check_failed",)
    assert failed.verdict is not None and not failed.verdict.passed
    released = pathogen.assess_release(unit, treatment, make_check(), CHECKED_AT)
    assert released.eligible and released.reason_codes == ()


def test_release_refuses_terminal_and_expired_units() -> None:
    treatment, check = make_treatment(), make_check()
    discarded = make_unit(status=ComponentStatus.DISCARDED,
                          discard_reason=DiscardReason.QUALITY_FAILURE)
    assert pathogen.assess_release(discarded, treatment, check,
                                   CHECKED_AT).reason_codes == ("unit_not_releasable",)
    available = make_unit(status=ComponentStatus.AVAILABLE)
    assert pathogen.assess_release(available, treatment, check, CHECKED_AT).eligible
    expired_at = available.expires_at
    assert pathogen.assess_release(available, treatment, check,
                                   expired_at).reason_codes == ("component_expired",)
    just_inside = expired_at - timedelta(seconds=1)
    assert pathogen.assess_release(available, treatment, check, just_inside).eligible


def test_plasma_release_on_haemolysis_alone() -> None:
    unit = plasma_unit()
    treatment = make_treatment(unit, METHYLENE_BLUE)
    check = make_check(pre_platelet_yield=None, post_platelet_yield=None,
                       haemolysis_percent=Fraction(1, 5))
    assert pathogen.assess_release(unit, treatment, check, CHECKED_AT).eligible
