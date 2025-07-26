"""Transfusion reaction workup domain: vitals, grading, imputability."""

from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import refused
from veinline.reactions import (
    AlternativeCause,
    ImputabilityLevel,
    SeverityGrade,
    TransfusionReaction,
    TransfusionReactionType,
    VitalDelta,
    VitalSigns,
    analyse_vitals,
    assess_imputability,
    assess_workup,
    discriminate_trali_taco,
    grade_reaction,
    normalise_evidence,
    reporting_deadlines,
    required_workup,
    validate_transfusion_reaction,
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


T = TransfusionReactionType
A = AlternativeCause
CALM_DELTA = analyse_vitals(PRE, PRE)
FEVER_DELTA = analyse_vitals(PRE, VitalSigns(385, 120, 80, 90, 16, 98))
DROP_DELTA = analyse_vitals(PRE, VitalSigns(370, 85, 60, 90, 16, 98))


Case = tuple[T, int, tuple[str, ...], A, VitalDelta, ImputabilityLevel, tuple[str, ...]]


@pytest.mark.parametrize("case", [
    (T.HAEMOLYTIC_ACUTE, 60, ("repeat_group_mismatch",), A.NONE, CALM_DELTA,
     ImputabilityLevel.DEFINITE, ("repeat_group_mismatch",)),
    (T.HAEMOLYTIC_ACUTE, 60, ("clerical_error",), A.POSSIBLE, CALM_DELTA,
     ImputabilityLevel.PROBABLE, ("clerical_error", "possible_alternative_cause")),
    (T.SEPTIC, 120, ("culture_same_organism",), A.NONE, CALM_DELTA,
     ImputabilityLevel.DEFINITE, ("culture_same_organism",)),
    (T.HAEMOLYTIC_DELAYED, 20000, ("dat_positive", "antibody_identified"), A.NONE,
     CALM_DELTA, ImputabilityLevel.PROBABLE, ("dat_positive", "antibody_identified")),
    (T.TRALI, 360, ("donor_antibody_positive",), A.POSSIBLE, CALM_DELTA,
     ImputabilityLevel.POSSIBLE, ("donor_antibody_positive", "possible_alternative_cause")),
    (T.TACO, 721, ("bnp_elevated",), A.NONE, CALM_DELTA,
     ImputabilityLevel.UNLIKELY, ("outside_onset_window",)),
    (T.TACO, 800, ("bnp_normal",), A.NONE, CALM_DELTA,
     ImputabilityLevel.EXCLUDED, ("outside_onset_window", "bnp_normal")),
    (T.ALLERGIC, -5, ("tryptase_elevated",), A.NONE, CALM_DELTA,
     ImputabilityLevel.EXCLUDED, ("onset_before_transfusion",)),
    (T.HAEMOLYTIC_ACUTE, 60, ("dat_negative",), A.DEFINITE, CALM_DELTA,
     ImputabilityLevel.EXCLUDED, ("definite_alternative_cause", "dat_negative")),
    (T.HAEMOLYTIC_ACUTE, 60, ("dat_positive",), A.DEFINITE, CALM_DELTA,
     ImputabilityLevel.UNLIKELY, ("definite_alternative_cause",)),
    (T.SEPTIC, 60, ("culture_negative",), A.NONE, CALM_DELTA,
     ImputabilityLevel.UNLIKELY, ("culture_negative",)),
    (T.FEBRILE, 60, ("culture_negative", "dat_negative"), A.NONE, FEVER_DELTA,
     ImputabilityLevel.PROBABLE, ("exclusion_workup_negative",)),
    (T.HYPOTENSIVE, 30, (), A.NONE, DROP_DELTA,
     ImputabilityLevel.PROBABLE, ("hypotension_pattern",)),
    (T.ALLERGIC, 30, (), A.NONE, CALM_DELTA,
     ImputabilityLevel.POSSIBLE, ("timing_compatible_only",)),
])
def test_assess_imputability_exact(case: Case) -> None:
    kind, minutes, evidence, alternative, delta, level, reasons = case
    result = assess_imputability(kind, onset_minutes=minutes, evidence=evidence,
                                 alternative=alternative, delta=delta)
    assert result.level is level and result.reasons == reasons
    assert result.timing_compatible is (0 <= minutes <= result.window_minutes)


def test_required_workup_core_plus_type_panel() -> None:
    core = ("clerical_check", "unit_inspection", "repeat_group", "dat")
    assert required_workup(T.SEPTIC) == (
        *core, "blood_culture_patient", "blood_culture_unit", "gram_stain_unit")
    assert required_workup(T.HAEMOLYTIC_ACUTE)[-3:] == (
        "renal_function", "coagulation_screen", "urine_haemoglobin")
    for kind in T:
        assert required_workup(kind)[:4] == core
        assert len(set(required_workup(kind))) == len(required_workup(kind))


def test_assess_workup_exact_fraction_and_missing() -> None:
    result = assess_workup(T.ALLERGIC, ("dat", "tryptase", "bnp"))  # bnp is extra
    assert result.completed == ("dat", "tryptase")
    assert result.missing == ("clerical_check", "unit_inspection", "repeat_group")
    assert result.completion == Fraction(2, 5) and not result.complete
    full = assess_workup(T.ALLERGIC, required_workup(T.ALLERGIC))
    assert full.complete and full.completion == Fraction(1, 1)
    refused("unknown_workup_test", lambda: assess_workup(T.ALLERGIC, ("mri",)))


@pytest.mark.parametrize(("minutes", "evidence", "post", "points", "verdict"), [
    (120, ("bilateral_infiltrates", "donor_antibody_positive", "bnp_normal"),
     VitalSigns(385, 85, 60, 110, 28, 88), (9, 0), "trali"),
    (600, ("fluid_overload", "bnp_elevated", "diuretic_response", "raised_jvp"),
     VitalSigns(370, 160, 95, 90, 24, 92), (1, 9), "taco"),
    (120, ("bilateral_infiltrates", "fluid_overload", "bnp_elevated"),
     PRE, (3, 4), "indeterminate"),
    (120, ("bilateral_infiltrates", "donor_antibody_positive", "fluid_overload",
           "bnp_elevated"), PRE, (5, 4), "both_possible"),
    (600, ("bilateral_infiltrates", "donor_antibody_positive", "fluid_overload",
           "bnp_elevated"), PRE, (4, 5), "both_possible"),
])
def test_discriminate_trali_taco_exact(minutes: int, evidence: tuple[str, ...],
                                       post: VitalSigns, points: tuple[int, int],
                                       verdict: str) -> None:
    result = discriminate_trali_taco(onset_minutes=minutes, evidence=evidence,
                                     delta=analyse_vitals(PRE, post))
    assert (result.trali_points, result.taco_points) == points
    assert result.verdict == verdict


def test_discriminate_both_possible_when_both_strong() -> None:
    result = discriminate_trali_taco(
        onset_minutes=120, delta=CALM_DELTA,
        evidence=("bilateral_infiltrates", "donor_antibody_positive",
                  "fluid_overload", "bnp_elevated", "diuretic_response"))
    assert (result.trali_points, result.taco_points) == (5, 6)
    assert result.verdict == "both_possible"
    assert "onset_within_6h" in result.trali_reasons



NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def make_reaction(**overrides: object) -> TransfusionReaction:
    fields: dict[str, object] = {
        "reaction_id": "RX-1", "patient_ref": "PAT-1", "unit_id": "U-1",
        "reaction_type": T.FEBRILE, "onset_at": NOW - timedelta(hours=2),
        "reported_at": NOW - timedelta(hours=1), "onset_minutes": 60,
        "grade": SeverityGrade.GRADE_1, "imputability": ImputabilityLevel.POSSIBLE,
        "alternative_cause": A.NONE, "symptoms": "rigors",
        "evidence": ("transfusion_stopped",), "recorded_by": "nurse-1"}
    fields.update(overrides)
    return TransfusionReaction(**fields)  # type: ignore[arg-type]


def test_validate_transfusion_reaction_normalises() -> None:
    checked = validate_transfusion_reaction(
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
    refused(code, lambda: validate_transfusion_reaction(
        make_reaction(**overrides), now=NOW))
