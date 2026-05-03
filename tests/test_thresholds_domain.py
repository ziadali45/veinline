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


def test_hb_thresholds_exact_by_indication() -> None:
    expected = {"stable_restrictive": 70, "cardiac_surgery": 80,
                "orthopaedic_surgery": 80, "cardiovascular_disease": 80,
                "symptomatic_anaemia": 80}
    for name, threshold in expected.items():
        policy = th.POLICIES[th.ThresholdContext.parse(name)]
        assert policy.threshold == threshold and policy.unit_label == "g/L"
    acs = th.POLICIES[th.ThresholdContext.ACUTE_CORONARY_SYNDROME]
    assert (acs.threshold, acs.band_upper, acs.target) == (80, 90, 90)
    for name in ("active_bleeding", "haemodynamic_instability"):
        assert th.POLICIES[th.ThresholdContext.parse(name)].trigger is th.Trigger.ALWAYS


def test_platelet_thresholds_exact_by_procedure() -> None:
    expected = {"prophylaxis": 10, "prophylaxis_high_risk": 20,
                "central_venous_catheter": 20, "lumbar_puncture": 40,
                "major_surgery": 50, "platelet_active_bleeding": 50,
                "neurosurgery": 100, "posterior_eye_surgery": 100,
                "intracranial_bleeding": 100}
    for name, threshold in expected.items():
        policy = th.POLICIES[th.ThresholdContext.parse(name)]
        assert policy.threshold == threshold
        assert policy.component_type is ComponentType.PLATELETS


def test_plasma_and_fibrinogen_thresholds_exact() -> None:
    for name in ("plasma_active_bleeding", "plasma_pre_procedure", "warfarin_reversal"):
        policy = th.POLICIES[th.ThresholdContext.parse(name)]
        assert policy.threshold == Fraction(3, 2) and policy.trigger in (
            th.Trigger.ABOVE, th.Trigger.CONSIDER)
    assert th.POLICIES[th.ThresholdContext.OBSTETRIC_BLEEDING].threshold == 2
    for name in ("fibrinogen_bleeding", "fibrinogen_cardiac_surgery", "trauma_bleeding"):
        assert th.POLICIES[th.ThresholdContext.parse(name)].threshold == Fraction(3, 2)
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
