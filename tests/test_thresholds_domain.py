"""Threshold policy tables and decision validation, exact boundaries."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

import pytest

from conftest import refused
from veinline import thresholds as th
from veinline.blood import ComponentType

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)


def decision(**changes: object) -> th.ThresholdDecision:
    base = th.ThresholdDecision(
        "TH-1", "PAT-1", ComponentType.RED_CELLS, th.ThresholdContext.STABLE_RESTRICTIVE,
        65, None, None, None, None, 1, False, th.OverrideReason.NONE, "", NOW, "nurse-1")
    return replace(base, **changes)  # type: ignore[arg-type]


def policy_named(name: str) -> th.ThresholdPolicy:
    return th.POLICIES[th.ThresholdContext.parse(name)]


def test_hb_thresholds_exact_by_indication() -> None:
    expected = {"stable_restrictive": 70, "cardiac_surgery": 80,
                "orthopaedic_surgery": 80, "cardiovascular_disease": 80,
                "symptomatic_anaemia": 80}
    for name, threshold in expected.items():
        policy = policy_named(name)
        assert policy.threshold == threshold and policy.unit_label == "g/L"
    acs = th.POLICIES[th.ThresholdContext.ACUTE_CORONARY_SYNDROME]
    assert (acs.threshold, acs.band_upper, acs.target) == (80, 90, 90)
    for name in ("active_bleeding", "haemodynamic_instability"):
        assert policy_named(name).trigger is th.Trigger.ALWAYS


def test_platelet_thresholds_exact_by_procedure() -> None:
    expected = {"prophylaxis": 10, "prophylaxis_high_risk": 20,
                "central_venous_catheter": 20, "lumbar_puncture": 40,
                "major_surgery": 50, "platelet_active_bleeding": 50,
                "neurosurgery": 100, "posterior_eye_surgery": 100,
                "intracranial_bleeding": 100}
    for name, threshold in expected.items():
        policy = policy_named(name)
        assert policy.threshold == threshold
        assert policy.component_type is ComponentType.PLATELETS


def test_plasma_and_fibrinogen_thresholds_exact() -> None:
    for name in ("plasma_active_bleeding", "plasma_pre_procedure", "warfarin_reversal"):
        policy = policy_named(name)
        assert policy.threshold == Fraction(3, 2) and policy.trigger in (
            th.Trigger.ABOVE, th.Trigger.CONSIDER)
    assert th.POLICIES[th.ThresholdContext.OBSTETRIC_BLEEDING].threshold == 2
    for name in ("fibrinogen_bleeding", "fibrinogen_cardiac_surgery", "trauma_bleeding"):
        assert policy_named(name).threshold == Fraction(3, 2)
    assert th.POLICIES[th.ThresholdContext.PLASMA_VOLUME_EXPANSION].trigger is th.Trigger.NEVER


def test_validate_normalises_and_refuses_incoherent_inputs() -> None:
    stored = th.validate_decision(decision(patient_ref=" PAT-1 ", notes=" ward "))
    assert (stored.patient_ref, stored.notes, stored.measurement) == ("PAT-1", "ward", 65)
    refused("context_component_mismatch",
            lambda: th.validate_decision(decision(component_type=ComponentType.PLATELETS)))
    refused("missing_hb_g_l", lambda: th.validate_decision(decision(hb_g_l=None)))
    refused("measurement_not_applicable",
            lambda: th.validate_decision(decision(platelet_count=50)))
    refused("hb_g_l_out_of_range", lambda: th.validate_decision(decision(hb_g_l=19)))
    refused("weight_not_applicable",
            lambda: th.validate_decision(decision(weight_grams=70_000)))
    refused("units_given_out_of_range", lambda: th.validate_decision(decision(units_given=21)))
    refused("reassessment_without_units",
            lambda: th.validate_decision(decision(reassessed_between_units=True)))
    refused("justification_without_override",
            lambda: th.validate_decision(decision(override_justification="because reasons")))
    refused("override_justification_required", lambda: th.validate_decision(
        decision(override_reason=th.OverrideReason.SYMPTOMATIC, override_justification="short")))
    with pytest.raises(Exception) as caught:
        th.validate_decision(decision(decided_at=datetime(2026, 12, 25, 9, 0)))
    assert getattr(caught.value, "code", "") == "naive_datetime"


def judged(**changes: object) -> th.ThresholdAssessment:
    return th.assess_decision(decision(**changes))


def component_judged(component: ComponentType, context: str, units: int,
                     **kw: object) -> th.ThresholdAssessment:
    return judged(component_type=component, context=th.ThresholdContext.parse(context),
                  hb_g_l=None, units_given=units, **kw)


def platelet(count: int, context: str, units: int = 1, **kw: object) -> th.ThresholdAssessment:
    return component_judged(ComponentType.PLATELETS, context, units,
                            platelet_count=count, **kw)


def plasma(inr: Fraction, context: str, units: int, **kw: object) -> th.ThresholdAssessment:
    return component_judged(ComponentType.PLASMA, context, units, inr=inr,
                            weight_grams=70_000, **kw)


def cryo(fib: Fraction, context: str, units: int = 1, **kw: object) -> th.ThresholdAssessment:
    return component_judged(ComponentType.CRYOPRECIPITATE, context, units,
                            fibrinogen_g_l=fib, **kw)


OVERRIDE = {"override_justification": "documented clinical reason"}


def test_red_cell_boundaries_and_acs_band_exact() -> None:
    assert judged(hb_g_l=69).classification is th.Appropriateness.APPROPRIATE
    at_line = judged(hb_g_l=70)
    assert at_line.standing is th.IndicationStanding.BORDERLINE
    assert at_line.classification is th.Appropriateness.BORDERLINE and at_line.margin == 0
    assert judged(hb_g_l=71).classification is th.Appropriateness.INAPPROPRIATE
    cardiac = th.ThresholdContext.CARDIAC_SURGERY
    assert judged(hb_g_l=79, context=cardiac).standing is th.IndicationStanding.INDICATED
    assert judged(hb_g_l=80, context=cardiac).standing is th.IndicationStanding.BORDERLINE
    acs = th.ThresholdContext.ACUTE_CORONARY_SYNDROME
    standings = [judged(hb_g_l=hb, context=acs).standing for hb in (79, 80, 90, 91)]
    assert standings == [th.IndicationStanding.INDICATED, th.IndicationStanding.BORDERLINE,
                         th.IndicationStanding.BORDERLINE, th.IndicationStanding.NOT_INDICATED]
    in_band = judged(hb_g_l=85, context=acs,
                     override_reason=th.OverrideReason.CARDIAC_ISCHAEMIA, **OVERRIDE)
    assert in_band.classification is th.Appropriateness.APPROPRIATE_WITH_OVERRIDE
    assert in_band.reason_codes == ("standing_borderline",
                                    "borderline_given_with_override", "cardiac_ischaemia",
                                    "single_unit")


def test_withholding_and_giving_overrides_classified_exactly() -> None:
    withheld = judged(hb_g_l=65, units_given=0)
    assert withheld.classification is th.Appropriateness.INAPPROPRIATE
    assert withheld.inappropriate and withheld.recommended_units_now == 1
    refusal = judged(hb_g_l=65, units_given=0,
                     override_reason=th.OverrideReason.PATIENT_REFUSAL, **OVERRIDE)
    assert refusal.classification is th.Appropriateness.APPROPRIATE_WITH_OVERRIDE
    wrong = judged(hb_g_l=65, units_given=0,
                   override_reason=th.OverrideReason.SYMPTOMATIC, **OVERRIDE)
    assert wrong.classification is th.Appropriateness.INAPPROPRIATE
    assert judged(hb_g_l=95, units_given=0).classification is th.Appropriateness.APPROPRIATE
    symptomatic = judged(hb_g_l=85, override_reason=th.OverrideReason.SYMPTOMATIC, **OVERRIDE)
    assert symptomatic.classification is th.Appropriateness.APPROPRIATE_WITH_OVERRIDE
    refusal_given = judged(hb_g_l=85, override_reason=th.OverrideReason.PATIENT_REFUSAL,
                           **OVERRIDE)
    assert refusal_given.classification is th.Appropriateness.INAPPROPRIATE


def test_single_unit_policy_and_dose_bounds_exact() -> None:
    two = judged(hb_g_l=60, units_given=2)
    assert two.classification is th.Appropriateness.INAPPROPRIATE
    assert "multiple_units_without_reassessment" in two.reason_codes
    assert not two.single_unit_compliant and two.estimated_units_to_target == 2
    reassessed = judged(hb_g_l=60, units_given=2, reassessed_between_units=True)
    assert reassessed.classification is th.Appropriateness.APPROPRIATE
    excess = judged(hb_g_l=60, units_given=3, reassessed_between_units=True)
    assert excess.classification is th.Appropriateness.INAPPROPRIATE
    assert "dose_above_maximum" in excess.reason_codes
    bleeding = judged(hb_g_l=120, units_given=4,
                      context=th.ThresholdContext.ACTIVE_BLEEDING)
    assert bleeding.classification is th.Appropriateness.APPROPRIATE
    assert bleeding.margin is None and bleeding.maximum_units == 20
    one = judged(hb_g_l=65)
    assert (one.reassess_after_minutes, one.reassess_by_minutes) == (15, 240)
    assert one.reassessment_lab == "haemoglobin and symptoms" and one.margin == 5


def test_platelet_procedure_boundaries_and_dysfunction() -> None:
    assert platelet(9, "prophylaxis").standing is th.IndicationStanding.INDICATED
    assert platelet(10, "prophylaxis").standing is th.IndicationStanding.BORDERLINE
    assert platelet(11, "prophylaxis", units=0).classification is th.Appropriateness.APPROPRIATE
    assert platelet(49, "major_surgery").classification is th.Appropriateness.APPROPRIATE
    assert platelet(99, "neurosurgery").standing is th.IndicationStanding.INDICATED
    assert platelet(100, "neurosurgery").standing is th.IndicationStanding.BORDERLINE
    dysfunction = platelet(200, "platelet_dysfunction")
    assert dysfunction.classification is th.Appropriateness.APPROPRIATE
    antiplatelet = platelet(80, "major_surgery",
                            override_reason=th.OverrideReason.ANTIPLATELET_THERAPY, **OVERRIDE)
    assert antiplatelet.classification is th.Appropriateness.APPROPRIATE_WITH_OVERRIDE
    surgical = platelet(10, "major_surgery")
    assert surgical.estimated_units_to_target == 3  # ceil((75-10)/30)
    assert (surgical.reassess_after_minutes, surgical.reassess_by_minutes) == (10, 60)


def test_plasma_inr_dose_and_never_indications_exact() -> None:
    indicated = plasma(Fraction(8, 5), "plasma_active_bleeding", 4)
    assert indicated.classification is th.Appropriateness.APPROPRIATE
    assert indicated.recommended_dose_ml == 1050  # 15 mL/kg at 70 kg
    assert (indicated.minimum_units, indicated.maximum_units) == (3, 5)
    assert indicated.recommended_units_now == 5 and indicated.margin == Fraction(1, 10)
    assert plasma(Fraction(8, 5), "plasma_active_bleeding", 2).classification is (
        th.Appropriateness.INAPPROPRIATE)
    assert plasma(Fraction(8, 5), "plasma_active_bleeding", 6).classification is (
        th.Appropriateness.INAPPROPRIATE)
    assert plasma(Fraction(3, 2), "plasma_pre_procedure", 0).standing is (
        th.IndicationStanding.BORDERLINE)
    assert plasma(Fraction(7, 5), "plasma_pre_procedure", 4).classification is (
        th.Appropriateness.INAPPROPRIATE)
    warfarin = plasma(Fraction(3), "warfarin_reversal", 4,
                      override_reason=th.OverrideReason.PCC_UNAVAILABLE, **OVERRIDE)
    assert warfarin.classification is th.Appropriateness.APPROPRIATE_WITH_OVERRIDE
    volume = plasma(Fraction(1), "plasma_volume_expansion", 2,
                    override_reason=th.OverrideReason.CLINICIAN_JUDGEMENT, **OVERRIDE)
    assert volume.classification is th.Appropriateness.INAPPROPRIATE
    massive = plasma(Fraction(1), "massive_transfusion", 4)
    assert massive.classification is th.Appropriateness.APPROPRIATE
    assert (massive.reassess_after_minutes, massive.reassess_by_minutes) == (30, 60)


def test_fibrinogen_thresholds_and_pool_estimate_exact() -> None:
    indicated = cryo(Fraction(7, 5), "fibrinogen_bleeding", units=2,
                     reassessed_between_units=True)
    assert indicated.classification is th.Appropriateness.APPROPRIATE
    assert indicated.estimated_units_to_target == 2  # ceil((2-7/5)/(1/2))
    assert cryo(Fraction(3, 2), "fibrinogen_bleeding").standing is (
        th.IndicationStanding.BORDERLINE)
    assert cryo(Fraction(19, 10), "obstetric_bleeding").standing is (
        th.IndicationStanding.INDICATED)
    assert cryo(Fraction(2), "obstetric_bleeding").standing is (
        th.IndicationStanding.BORDERLINE)
    assert cryo(Fraction(21, 10), "obstetric_bleeding", units=0).classification is (
        th.Appropriateness.APPROPRIATE)
    assert cryo(Fraction(1), "trauma_bleeding", units=2).classification is (
        th.Appropriateness.APPROPRIATE)  # bleeding exception to single-pool
