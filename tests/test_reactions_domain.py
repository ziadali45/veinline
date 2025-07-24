"""Transfusion reaction workup domain: vitals, grading, imputability."""

from datetime import datetime, timedelta, timezone

import pytest

from conftest import refused
from veinline.reactions import (
    SeverityGrade,
    TransfusionReactionType,
    VitalSigns,
    analyse_vitals,
    grade_reaction,
    normalise_evidence,
    reporting_deadlines,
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



@pytest.mark.parametrize(("evidence", "post", "grade", "reasons"), [
    ((), PRE, SeverityGrade.GRADE_1, ("symptoms_only",)),
    (("transfusion_stopped",), PRE, SeverityGrade.GRADE_1, ("symptoms_only",)),
    (("transfusion_stopped", "treatment_given"), PRE, SeverityGrade.GRADE_2,
     ("stopped_and_treated",)),
    (("hospitalisation_prolonged",), PRE, SeverityGrade.GRADE_2,
     ("hospitalisation_prolonged",)),
    ((), VitalSigns(390, 120, 80, 72, 16, 98), SeverityGrade.GRADE_2, ("high_fever",)),
    ((), VitalSigns(370, 85, 60, 72, 16, 98), SeverityGrade.GRADE_2, ("hypotension",)),
    (("vasopressor", "icu_admission"), PRE, SeverityGrade.GRADE_3,
     ("vasopressor", "icu_admission")),
    (("airway_compromise",), PRE, SeverityGrade.GRADE_3, ("airway_compromise",)),
    ((), VitalSigns(370, 120, 80, 72, 16, 84), SeverityGrade.GRADE_3, ("severe_hypoxia",)),
    (("death", "icu_admission"), PRE, SeverityGrade.GRADE_4, ("death",)),
])
def test_grade_reaction_exact(evidence: tuple[str, ...], post: VitalSigns,
                              grade: SeverityGrade, reasons: tuple[str, ...]) -> None:
    result = grade_reaction(evidence, analyse_vitals(PRE, post))
    assert result.grade is grade and result.reasons == reasons


def test_reporting_deadlines_by_grade_exact() -> None:
    onset = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    expected = {SeverityGrade.GRADE_1: (168, 720), SeverityGrade.GRADE_2: (72, 336),
                SeverityGrade.GRADE_3: (24, 168), SeverityGrade.GRADE_4: (1, 24)}
    for grade, (notify, report) in expected.items():
        deadlines = reporting_deadlines(grade, onset)
        assert deadlines.notify_by == onset + timedelta(hours=notify)
        assert deadlines.report_by == onset + timedelta(hours=report)
        assert not deadlines.notify_overdue(deadlines.notify_by)
        assert deadlines.notify_overdue(deadlines.notify_by + timedelta(seconds=1))
        assert deadlines.report_overdue(deadlines.report_by + timedelta(seconds=1))
