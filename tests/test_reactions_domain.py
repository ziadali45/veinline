"""Transfusion reaction workup domain: vitals, grading, imputability."""

from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import NOW, refused
from veinline import reactions as rx

PRE = rx.VitalSigns(370, 120, 80, 72, 16, 98)


def test_reaction_types_cover_the_workup_catalogue() -> None:
    assert [kind.value for kind in rx.TransfusionReactionType] == [
        "febrile", "allergic", "anaphylaxis", "trali", "taco",
        "haemolytic_acute", "haemolytic_delayed", "hypotensive", "septic"]
    assert rx.TransfusionReactionType.parse("haemolytic-acute") is (
        rx.TransfusionReactionType.HAEMOLYTIC_ACUTE)
    refused("unknown_transfusion_reaction_type",
            lambda: rx.TransfusionReactionType.parse("mystery"))


def test_severity_grade_numbers_and_severe_band() -> None:
    assert [grade.number for grade in rx.SeverityGrade] == [1, 2, 3, 4]
    assert [grade.is_severe for grade in rx.SeverityGrade] == [False, False, True, True]


def test_evidence_codes_validated_and_deduplicated() -> None:
    assert rx.normalise_evidence(("DAT-positive", "dat_positive", " death ")) == (
        "dat_positive", "death")
    refused("unknown_evidence", lambda: rx.normalise_evidence(("vibes",)))


@pytest.mark.parametrize(("post", "flags"), [
    (rx.VitalSigns(372, 118, 79, 74, 16, 98), ()),
    (rx.VitalSigns(380, 120, 80, 72, 16, 98), ("fever",)),  # exactly +1.0C to 38.0
    (rx.VitalSigns(379, 120, 80, 72, 16, 98), ()),  # 37.9 is not fever
    (rx.VitalSigns(390, 120, 80, 72, 16, 98), ("fever", "high_fever")),
    (rx.VitalSigns(370, 90, 60, 72, 16, 98), ("hypotension",)),  # exactly -30
    (rx.VitalSigns(370, 89, 60, 72, 16, 98), ("hypotension",)),
    (rx.VitalSigns(370, 150, 90, 72, 16, 98), ("hypertension",)),  # exactly +30
    (rx.VitalSigns(370, 120, 80, 92, 16, 98), ("tachycardia",)),  # exactly +20
    (rx.VitalSigns(370, 120, 80, 72, 24, 98), ("tachypnoea",)),  # exactly +8
    (rx.VitalSigns(370, 120, 80, 72, 16, 95), ("hypoxia",)),  # exactly -3
    (rx.VitalSigns(370, 120, 80, 72, 16, 84), ("hypoxia", "severe_hypoxia")),
])
def test_vital_delta_flags_at_exact_thresholds(post: rx.VitalSigns,
                                               flags: tuple[str, ...]) -> None:
    delta = rx.analyse_vitals(PRE, post)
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
    refused(code, lambda: rx.VitalSigns(*vitals))



@pytest.mark.parametrize(("evidence", "post", "grade", "reasons"), [
    ((), PRE, rx.SeverityGrade.GRADE_1, ("symptoms_only",)),
    (("transfusion_stopped",), PRE, rx.SeverityGrade.GRADE_1, ("symptoms_only",)),
    (("transfusion_stopped", "treatment_given"), PRE, rx.SeverityGrade.GRADE_2,
     ("stopped_and_treated",)),
    (("hospitalisation_prolonged",), PRE, rx.SeverityGrade.GRADE_2,
     ("hospitalisation_prolonged",)),
    ((), rx.VitalSigns(390, 120, 80, 72, 16, 98), rx.SeverityGrade.GRADE_2, ("high_fever",)),
    ((), rx.VitalSigns(370, 85, 60, 72, 16, 98), rx.SeverityGrade.GRADE_2, ("hypotension",)),
    (("vasopressor", "icu_admission"), PRE, rx.SeverityGrade.GRADE_3,
     ("vasopressor", "icu_admission")),
    (("airway_compromise",), PRE, rx.SeverityGrade.GRADE_3, ("airway_compromise",)),
    ((), rx.VitalSigns(370, 120, 80, 72, 16, 84), rx.SeverityGrade.GRADE_3, ("severe_hypoxia",)),
    (("death", "icu_admission"), PRE, rx.SeverityGrade.GRADE_4, ("death",)),
])
def test_grade_reaction_exact(evidence: tuple[str, ...], post: rx.VitalSigns,
                              grade: rx.SeverityGrade, reasons: tuple[str, ...]) -> None:
    result = rx.grade_reaction(evidence, rx.analyse_vitals(PRE, post))
    assert result.grade is grade and result.reasons == reasons


def test_reporting_deadlines_by_grade_exact() -> None:
    onset = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    expected = {rx.SeverityGrade.GRADE_1: (168, 720), rx.SeverityGrade.GRADE_2: (72, 336),
                rx.SeverityGrade.GRADE_3: (24, 168), rx.SeverityGrade.GRADE_4: (1, 24)}
    for grade, (notify, report) in expected.items():
        deadlines = rx.reporting_deadlines(grade, onset)
        assert deadlines.notify_by == onset + timedelta(hours=notify)
        assert deadlines.report_by == onset + timedelta(hours=report)
        assert not deadlines.notify_overdue(deadlines.notify_by)
        assert deadlines.notify_overdue(deadlines.notify_by + timedelta(seconds=1))
        assert deadlines.report_overdue(deadlines.report_by + timedelta(seconds=1))


T = rx.TransfusionReactionType
A = rx.AlternativeCause
CALM_DELTA = rx.analyse_vitals(PRE, PRE)
FEVER_DELTA = rx.analyse_vitals(PRE, rx.VitalSigns(385, 120, 80, 90, 16, 98))
DROP_DELTA = rx.analyse_vitals(PRE, rx.VitalSigns(370, 85, 60, 90, 16, 98))


Case = tuple[T, int, tuple[str, ...], A, rx.VitalDelta, rx.ImputabilityLevel, tuple[str, ...]]


@pytest.mark.parametrize("case", [
    (T.HAEMOLYTIC_ACUTE, 60, ("repeat_group_mismatch",), A.NONE, CALM_DELTA,
     rx.ImputabilityLevel.DEFINITE, ("repeat_group_mismatch",)),
    (T.HAEMOLYTIC_ACUTE, 60, ("clerical_error",), A.POSSIBLE, CALM_DELTA,
     rx.ImputabilityLevel.PROBABLE, ("clerical_error", "possible_alternative_cause")),
    (T.SEPTIC, 120, ("culture_same_organism",), A.NONE, CALM_DELTA,
     rx.ImputabilityLevel.DEFINITE, ("culture_same_organism",)),
    (T.HAEMOLYTIC_DELAYED, 20000, ("dat_positive", "antibody_identified"), A.NONE,
     CALM_DELTA, rx.ImputabilityLevel.PROBABLE, ("dat_positive", "antibody_identified")),
    (T.TRALI, 360, ("donor_antibody_positive",), A.POSSIBLE, CALM_DELTA,
     rx.ImputabilityLevel.POSSIBLE, ("donor_antibody_positive", "possible_alternative_cause")),
    (T.TACO, 721, ("bnp_elevated",), A.NONE, CALM_DELTA,
     rx.ImputabilityLevel.UNLIKELY, ("outside_onset_window",)),
    (T.TACO, 800, ("bnp_normal",), A.NONE, CALM_DELTA,
     rx.ImputabilityLevel.EXCLUDED, ("outside_onset_window", "bnp_normal")),
    (T.ALLERGIC, -5, ("tryptase_elevated",), A.NONE, CALM_DELTA,
     rx.ImputabilityLevel.EXCLUDED, ("onset_before_transfusion",)),
    (T.HAEMOLYTIC_ACUTE, 60, ("dat_negative",), A.DEFINITE, CALM_DELTA,
     rx.ImputabilityLevel.EXCLUDED, ("definite_alternative_cause", "dat_negative")),
    (T.HAEMOLYTIC_ACUTE, 60, ("dat_positive",), A.DEFINITE, CALM_DELTA,
     rx.ImputabilityLevel.UNLIKELY, ("definite_alternative_cause",)),
    (T.SEPTIC, 60, ("culture_negative",), A.NONE, CALM_DELTA,
     rx.ImputabilityLevel.UNLIKELY, ("culture_negative",)),
    (T.FEBRILE, 60, ("culture_negative", "dat_negative"), A.NONE, FEVER_DELTA,
     rx.ImputabilityLevel.PROBABLE, ("exclusion_workup_negative",)),
    (T.HYPOTENSIVE, 30, (), A.NONE, DROP_DELTA,
     rx.ImputabilityLevel.PROBABLE, ("hypotension_pattern",)),
    (T.ALLERGIC, 30, (), A.NONE, CALM_DELTA,
     rx.ImputabilityLevel.POSSIBLE, ("timing_compatible_only",)),
])
def test_assess_imputability_exact(case: Case) -> None:
    kind, minutes, evidence, alternative, delta, level, reasons = case
    result = rx.assess_imputability(kind, onset_minutes=minutes, evidence=evidence,
                                 alternative=alternative, delta=delta)
    assert result.level is level and result.reasons == reasons
    assert result.timing_compatible is (0 <= minutes <= result.window_minutes)


def test_required_workup_core_plus_type_panel() -> None:
    core = ("clerical_check", "unit_inspection", "repeat_group", "dat")
    assert rx.required_workup(T.SEPTIC) == (
        *core, "blood_culture_patient", "blood_culture_unit", "gram_stain_unit")
    assert rx.required_workup(T.HAEMOLYTIC_ACUTE)[-3:] == (
        "renal_function", "coagulation_screen", "urine_haemoglobin")
    for kind in T:
        assert rx.required_workup(kind)[:4] == core
        assert len(set(rx.required_workup(kind))) == len(rx.required_workup(kind))


def test_assess_workup_exact_fraction_and_missing() -> None:
    result = rx.assess_workup(T.ALLERGIC, ("dat", "tryptase", "bnp"))  # bnp is extra
    assert result.completed == ("dat", "tryptase")
    assert result.missing == ("clerical_check", "unit_inspection", "repeat_group")
    assert result.completion == Fraction(2, 5) and not result.complete
    full = rx.assess_workup(T.ALLERGIC, rx.required_workup(T.ALLERGIC))
    assert full.complete and full.completion == Fraction(1, 1)
    refused("unknown_workup_test", lambda: rx.assess_workup(T.ALLERGIC, ("mri",)))


@pytest.mark.parametrize(("minutes", "evidence", "post", "points", "verdict"), [
    (120, ("bilateral_infiltrates", "donor_antibody_positive", "bnp_normal"),
     rx.VitalSigns(385, 85, 60, 110, 28, 88), (9, 0), "trali"),
    (600, ("fluid_overload", "bnp_elevated", "diuretic_response", "raised_jvp"),
     rx.VitalSigns(370, 160, 95, 90, 24, 92), (1, 9), "taco"),
    (120, ("bilateral_infiltrates", "fluid_overload", "bnp_elevated"),
     PRE, (3, 4), "indeterminate"),
    (120, ("bilateral_infiltrates", "donor_antibody_positive", "fluid_overload",
           "bnp_elevated"), PRE, (5, 4), "both_possible"),
    (600, ("bilateral_infiltrates", "donor_antibody_positive", "fluid_overload",
           "bnp_elevated"), PRE, (4, 5), "both_possible"),
])
def test_discriminate_trali_taco_exact(minutes: int, evidence: tuple[str, ...],
                                       post: rx.VitalSigns, points: tuple[int, int],
                                       verdict: str) -> None:
    result = rx.discriminate_trali_taco(onset_minutes=minutes, evidence=evidence,
                                     delta=rx.analyse_vitals(PRE, post))
    assert (result.trali_points, result.taco_points) == points
    assert result.verdict == verdict


def test_discriminate_both_possible_when_both_strong() -> None:
    result = rx.discriminate_trali_taco(
        onset_minutes=120, delta=CALM_DELTA,
        evidence=("bilateral_infiltrates", "donor_antibody_positive",
                  "fluid_overload", "bnp_elevated", "diuretic_response"))
    assert (result.trali_points, result.taco_points) == (5, 6)
    assert result.verdict == "both_possible"
    assert "onset_within_6h" in result.trali_reasons





def make_reaction(**overrides: object) -> rx.TransfusionReaction:
    fields: dict[str, object] = {
        "reaction_id": "RX-7", "patient_ref": "PAT-7", "unit_id": "U-7",
        "reaction_type": T.FEBRILE, "onset_at": NOW - timedelta(hours=2),
        "reported_at": NOW - timedelta(hours=1), "onset_minutes": 60,
        "grade": rx.SeverityGrade.GRADE_1, "imputability": rx.ImputabilityLevel.POSSIBLE,
        "alternative_cause": A.NONE, "symptoms": "rigors",
        "evidence": ("transfusion_stopped",), "recorded_by": "nurse-1"}
    return rx.TransfusionReaction(**{**fields, **overrides})  # type: ignore[arg-type]


def test_validate_transfusion_reaction_normalises() -> None:
    checked = rx.validate_transfusion_reaction(
        make_reaction(symptoms="  rigors ", evidence=("DAT-positive",)), now=NOW)
    assert checked.symptoms == "rigors" and checked.evidence == ("dat_positive",)


@pytest.mark.parametrize(("overrides", "code"), [
    ({"reported_at": NOW - timedelta(hours=3)}, "reported_before_onset"),
    ({"reported_at": NOW + timedelta(hours=1)}, "future_reported_at"),
    ({"onset_minutes": -1}, "negative_onset_minutes"),
    ({"symptoms": " "}, "blank_symptoms"),
    ({"patient_ref": "PAT 1"}, "invalid_patient_ref"),
])
def test_validate_transfusion_reaction_refusals(overrides: dict[str, object],
                                                code: str) -> None:
    refused(code, lambda: rx.validate_transfusion_reaction(
        make_reaction(**overrides), now=NOW))


def test_discriminate_onset_beyond_taco_window_scores_no_timing() -> None:
    result = rx.discriminate_trali_taco(onset_minutes=900, evidence=(),
                                         delta=CALM_DELTA)
    assert (result.trali_points, result.taco_points, result.verdict) == (
        0, 0, "indeterminate")
