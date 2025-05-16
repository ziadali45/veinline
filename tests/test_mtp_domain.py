"""MTP activation criteria: ABC score and shock index, exact edges."""

from fractions import Fraction

import pytest

from conftest import refused
from veinline import mtp


def assess(mechanism: mtp.Mechanism = mtp.Mechanism.BLUNT, sbp: int = 120,
           hr: int = 80, fast: bool = False) -> mtp.ActivationVerdict:
    return mtp.assess_activation(mtp.ActivationAssessment("PAT-1", mechanism, sbp, hr, fast))


@pytest.mark.parametrize(("mechanism", "sbp", "hr", "fast", "score"), [
    (mtp.Mechanism.BLUNT, 120, 80, False, 0),
    (mtp.Mechanism.PENETRATING, 120, 80, False, 1),
    (mtp.Mechanism.BLUNT, 90, 80, False, 1),    # 90 scores, boundary inclusive
    (mtp.Mechanism.BLUNT, 91, 80, False, 0),
    (mtp.Mechanism.BLUNT, 120, 120, False, 1),  # 120 scores, boundary inclusive
    (mtp.Mechanism.BLUNT, 120, 119, False, 0),
    (mtp.Mechanism.OTHER, 120, 80, True, 1),
    (mtp.Mechanism.PENETRATING, 80, 130, True, 4),
])
def test_abc_score_exact(mechanism: mtp.Mechanism, sbp: int, hr: int, fast: bool,
                         score: int) -> None:
    verdict = assess(mechanism, sbp, hr, fast)
    assert verdict.abc_score == score
    assert len(verdict.abc_criteria) == score


def test_abc_criteria_named_in_order() -> None:
    verdict = assess(mtp.Mechanism.PENETRATING, 80, 130, True)
    assert verdict.abc_criteria == ("penetrating_mechanism", "systolic_bp_at_or_below_90",
                                    "heart_rate_at_or_above_120", "fast_positive")
    assert verdict.reasons == ("abc_score_at_least_2", "shock_index_at_least_1")
    assert verdict.criteria_met is True


def test_shock_index_is_exact_fraction() -> None:
    assert mtp.shock_index(120, 90) == Fraction(4, 3)
    assert mtp.shock_index(90, 120) == Fraction(3, 4)
    assert assess(sbp=100, hr=100).shock_index == Fraction(1)


def test_shock_index_alone_meets_criteria() -> None:
    verdict = assess(sbp=100, hr=100)  # blunt, no ABC point, index exactly 1
    assert verdict.abc_score == 0
    assert verdict.criteria_met is True
    assert verdict.reasons == ("shock_index_at_least_1",)


def test_abc_alone_meets_criteria_with_calm_physiology() -> None:
    verdict = assess(mtp.Mechanism.PENETRATING, sbp=120, hr=60, fast=True)
    assert verdict.abc_score == 2 and verdict.shock_index == Fraction(1, 2)
    assert verdict.criteria_met is True
    assert verdict.reasons == ("abc_score_at_least_2",)


def test_one_point_and_low_index_does_not_meet() -> None:
    verdict = assess(mtp.Mechanism.PENETRATING, sbp=110, hr=100)
    assert verdict.abc_score == 1 and verdict.criteria_met is False
    assert verdict.reasons == ()


def test_implausible_vitals_and_blank_patient_refused() -> None:
    refused("systolic_bp_out_of_range", lambda: assess(sbp=9))
    refused("systolic_bp_out_of_range", lambda: assess(sbp=301))
    refused("heart_rate_out_of_range", lambda: assess(hr=0))
    refused("heart_rate_out_of_range", lambda: mtp.shock_index(251, 100))
    blank = mtp.ActivationAssessment(" ", mtp.Mechanism.BLUNT, 100, 90)
    refused("invalid_patient_ref", lambda: mtp.validate_assessment(blank))
