"""Transfusion reaction workup domain: vitals, grading, imputability."""

import pytest

from conftest import refused
from veinline.reactions import (
    SeverityGrade,
    TransfusionReactionType,
    VitalSigns,
    analyse_vitals,
    normalise_evidence,
)

PRE = VitalSigns(370, 120, 80, 72, 16, 98)


def test_reaction_types_cover_the_workup_catalogue() -> None:
    assert [kind.value for kind in TransfusionReactionType] == [
        "febrile", "allergic", "anaphylaxis", "trali", "taco",
        "haemolytic_acute", "haemolytic_delayed", "hypotensive", "septic"]
    assert TransfusionReactionType.parse("haemolytic-acute") is (
        TransfusionReactionType.HAEMOLYTIC_ACUTE)
    refused("unknown_transfusion_reaction_type",
            lambda: TransfusionReactionType.parse("mystery"))


def test_severity_grade_numbers_and_severe_band() -> None:
    assert [grade.number for grade in SeverityGrade] == [1, 2, 3, 4]
    assert [grade.is_severe for grade in SeverityGrade] == [False, False, True, True]


def test_evidence_codes_validated_and_deduplicated() -> None:
    assert normalise_evidence(("DAT-positive", "dat_positive", " death ")) == (
        "dat_positive", "death")
    refused("unknown_evidence", lambda: normalise_evidence(("vibes",)))


@pytest.mark.parametrize(("post", "flags"), [
    (VitalSigns(372, 118, 79, 74, 16, 98), ()),
    (VitalSigns(380, 120, 80, 72, 16, 98), ("fever",)),  # exactly +1.0C to 38.0
    (VitalSigns(379, 120, 80, 72, 16, 98), ()),  # 37.9 is not fever
    (VitalSigns(390, 120, 80, 72, 16, 98), ("fever", "high_fever")),
    (VitalSigns(370, 90, 60, 72, 16, 98), ("hypotension",)),  # exactly -30
    (VitalSigns(370, 89, 60, 72, 16, 98), ("hypotension",)),
    (VitalSigns(370, 150, 90, 72, 16, 98), ("hypertension",)),  # exactly +30
    (VitalSigns(370, 120, 80, 92, 16, 98), ("tachycardia",)),  # exactly +20
    (VitalSigns(370, 120, 80, 72, 24, 98), ("tachypnoea",)),  # exactly +8
    (VitalSigns(370, 120, 80, 72, 16, 95), ("hypoxia",)),  # exactly -3
    (VitalSigns(370, 120, 80, 72, 16, 84), ("hypoxia", "severe_hypoxia")),
])
def test_vital_delta_flags_at_exact_thresholds(post: VitalSigns,
                                               flags: tuple[str, ...]) -> None:
    delta = analyse_vitals(PRE, post)
    assert delta.flags == flags
    assert delta.temp_tenths == post.temp_tenths - PRE.temp_tenths
    assert delta.systolic == post.systolic - PRE.systolic
    assert delta.spo2 == post.spo2 - PRE.spo2


@pytest.mark.parametrize(("vitals", "code"), [
    ((299, 120, 80, 72, 16, 98), "temp_tenths_out_of_range"),
    ((370, 39, 30, 72, 16, 98), "systolic_out_of_range"),
    ((370, 120, 120, 72, 16, 98), "diastolic_not_below_systolic"),
    ((370, 120, 80, 72, 16, 101), "spo2_out_of_range"),
])
def test_vital_signs_refuse_implausible_values(vitals: tuple[int, ...], code: str) -> None:
    refused(code, lambda: VitalSigns(*vitals))
