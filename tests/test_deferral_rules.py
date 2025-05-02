"""Deferral rule catalogue: integrity and exact durations."""

import json
from datetime import date

import pytest

from conftest import refused
from veinline.deferral_rules import (
    CATALOGUE_VERSION,
    QUESTIONS,
    RULES,
    DatedAnswer,
    IllnessKind,
    MedicationClass,
    MedicationUse,
    RiskExposure,
    RiskExposureKind,
    ScreeningAnswers,
    ScreeningOutcome,
    SurgeryKind,
    VaccinationKind,
    answers_from_payload,
    answers_payload,
    eligible_date,
    evaluate_screening,
    rule_for,
    validate_answers,
)
from veinline.deferrals import DeferralKind


def test_catalogue_is_versioned_with_unique_codes_and_questions() -> None:
    assert CATALOGUE_VERSION == "2026.1"
    codes = [rule.code for rule in RULES]
    assert len(codes) == len(set(codes)) == 30
    question_ids = {question.question_id for question in QUESTIONS}
    assert len(question_ids) == len(QUESTIONS) == 10
    assert {rule.question_id for rule in RULES} <= question_ids
    assert all(question.prompt and question.answer_hint for question in QUESTIONS)


def test_every_enum_subject_has_exactly_one_rule() -> None:
    subjects = [("medication", kind.value) for kind in MedicationClass]
    subjects += [("surgery", kind.value) for kind in SurgeryKind]
    subjects += [("illness", kind.value) for kind in IllnessKind]
    subjects += [("vaccination", kind.value) for kind in VaccinationKind]
    subjects += [("risk_exposure", kind.value) for kind in RiskExposureKind]
    for question_id, subject in subjects:
        assert rule_for(question_id, subject).subject == subject


@pytest.mark.parametrize(("question", "subject", "days"), [
    ("malaria_travel", "", 90), ("tattoo", "", 120), ("piercing", "", 120),
    ("medication", "antibiotic", 7), ("medication", "anticoagulant", 30),
    ("medication", "antiplatelet", 14), ("medication", "isotretinoin", 30),
    ("medication", "finasteride", 30), ("medication", "dutasteride", 180),
    ("medication", "acitretin", 1095), ("medication", "immunosuppressant", 90),
    ("surgery", "major", 180), ("surgery", "minor", 30),
    ("surgery", "dental_extraction", 7), ("pregnancy", "delivered", 182),
    ("breastfeeding", "ended", 28), ("illness", "fever", 14),
    ("illness", "gastroenteritis", 28), ("illness", "respiratory_infection", 14),
    ("illness", "malaria_episode", 1095), ("vaccination", "live", 28),
    ("vaccination", "inactivated", 2), ("risk_exposure", "sexual_risk_exposure", 90),
    ("risk_exposure", "needlestick_injury", 90),
    ("risk_exposure", "transfusion_received", 120),
    ("risk_exposure", "household_hepatitis_contact", 90),
])
def test_dated_rules_carry_their_duration(question: str, subject: str, days: int) -> None:
    rule = rule_for(question, subject)
    assert rule.kind is DeferralKind.TEMPORARY and rule.duration_days == days
    assert eligible_date(rule, date(2026, 1, 1)).toordinal() == date(2026, 1, 1).toordinal() + days


def test_open_ended_and_permanent_rules_have_no_duration() -> None:
    for question, subject in (("pregnancy", "current"), ("breastfeeding", "current")):
        rule = rule_for(question, subject)
        assert rule.kind is DeferralKind.TEMPORARY and rule.duration_days is None
    permanent = [rule for rule in RULES if rule.kind is DeferralKind.PERMANENT]
    assert [rule.code for rule in permanent] == [
        "risk_injecting_drug_use", "risk_organ_transplant"]
    assert all(rule.duration_days is None for rule in permanent)


ON = date(2026, 12, 24)


def test_validate_answers_cleans_region_and_accepts_empty() -> None:
    assert validate_answers(ScreeningAnswers(), on=ON) == ScreeningAnswers()
    cleaned = validate_answers(
        ScreeningAnswers(malaria_returned_on=date(2026, 12, 1), malaria_region="  Ghana "),
        on=ON)
    assert cleaned.malaria_region == "Ghana"


@pytest.mark.parametrize(("answers", "code"), [
    ({"malaria_region": "Ghana"}, "incomplete_malaria_answer"),
    ({"malaria_returned_on": date(2026, 12, 1)}, "incomplete_malaria_answer"),
    ({"pregnant": True, "delivered_on": date(2026, 1, 1)},
     "conflicting_pregnancy_answer"),
    ({"breastfeeding": True, "breastfeeding_ended_on": date(2026, 1, 1)},
     "conflicting_breastfeeding_answer"),
    ({"delivered_on": date(2026, 6, 1), "breastfeeding_ended_on": date(2026, 5, 1)},
     "breastfeeding_ended_before_delivery"),
    ({"tattoo_on": date(2026, 12, 25)}, "screening_date_in_future"),
    ({"piercing_on": date(2027, 1, 1)}, "screening_date_in_future"),
])
def test_validate_answers_refuses_bad_combinations(answers: dict, code: str) -> None:
    refused(code, lambda: validate_answers(ScreeningAnswers(**answers), on=ON))


def test_validate_answers_refuses_bad_medication_and_exposure() -> None:
    def check(answers: ScreeningAnswers) -> ScreeningAnswers:
        return validate_answers(answers, on=ON)

    ambiguous = MedicationUse(MedicationClass.ANTIBIOTIC, date(2026, 12, 1), still_taking=True)
    refused("ambiguous_medication_answer",
            lambda: check(ScreeningAnswers(medications=(ambiguous,))))
    refused("incomplete_medication_answer", lambda: check(
        ScreeningAnswers(medications=(MedicationUse(MedicationClass.ANTIBIOTIC),))))
    refused("screening_date_in_future", lambda: check(ScreeningAnswers(
        medications=(MedicationUse(MedicationClass.ANTIBIOTIC, date(2026, 12, 25)),))))
    refused("incomplete_risk_exposure_answer", lambda: check(ScreeningAnswers(
        risk_exposures=(RiskExposure(RiskExposureKind.NEEDLESTICK_INJURY),))))
    # Permanent exposures need no date; dated answers parse their kind.
    ok = ScreeningAnswers(
        risk_exposures=(RiskExposure(RiskExposureKind.INJECTING_DRUG_USE),),
        surgery=DatedAnswer("minor", date(2026, 12, 1)))
    assert check(ok) == ok
    refused("unknown_surgery_kind", lambda: check(
        ScreeningAnswers(surgery=DatedAnswer("huge", date(2026, 12, 1)))))
    refused("screening_date_in_future", lambda: check(
        ScreeningAnswers(illness=DatedAnswer("fever", date(2026, 12, 25)))))


def outcome(answers: ScreeningAnswers, on: date = ON) -> ScreeningOutcome:
    return evaluate_screening(answers, on=on)


def test_clean_and_expired_answers_are_eligible_on_the_day() -> None:
    result = outcome(ScreeningAnswers(tattoo_on=date(2026, 8, 26)))
    assert result.eligible and result.findings == ()
    assert result.earliest_eligible_on == ON and result.reassess_on is None
    assert not result.permanent and result.catalogue_version == CATALOGUE_VERSION


def test_boundary_day_before_eligible_date_still_defers() -> None:
    result = outcome(ScreeningAnswers(tattoo_on=date(2026, 8, 26)), on=date(2026, 12, 23))
    assert not result.eligible and result.rule_codes == ("tattoo_recent",)
    assert result.earliest_eligible_on == date(2026, 12, 24)
    assert result.reassess_on == date(2026, 12, 24)
    finding = result.findings[0]
    assert finding.anchor_on == date(2026, 8, 26) and finding.eligible_on == date(2026, 12, 24)
    assert finding.kind is DeferralKind.TEMPORARY


@pytest.mark.parametrize(("answers", "code", "eligible_on"), [
    (ScreeningAnswers(malaria_returned_on=date(2026, 10, 1), malaria_region="Ghana"),
     "malaria_travel_recent", date(2026, 12, 30)),
    (ScreeningAnswers(piercing_on=date(2026, 9, 1)), "piercing_recent", date(2026, 12, 30)),
    (ScreeningAnswers(medications=(MedicationUse(
        MedicationClass.DUTASTERIDE, date(2026, 7, 1)),)),
     "medication_dutasteride_washout", date(2026, 12, 28)),
    (ScreeningAnswers(surgery=DatedAnswer("major", date(2026, 7, 1))),
     "surgery_major_recent", date(2026, 12, 28)),
    (ScreeningAnswers(surgery=DatedAnswer("dental_extraction", date(2026, 12, 20))),
     "surgery_dental_extraction_recent", date(2026, 12, 27)),
    (ScreeningAnswers(delivered_on=date(2026, 7, 1)), "recent_delivery", date(2026, 12, 30)),
    (ScreeningAnswers(breastfeeding_ended_on=date(2026, 12, 10)),
     "breastfeeding_recently_ended", date(2027, 1, 7)),
    (ScreeningAnswers(illness=DatedAnswer("fever", date(2026, 12, 15))),
     "illness_fever_recent", date(2026, 12, 29)),
    (ScreeningAnswers(vaccination=DatedAnswer("live", date(2026, 12, 1))),
     "vaccination_live_recent", date(2026, 12, 29)),
    (ScreeningAnswers(vaccination=DatedAnswer("inactivated", date(2026, 12, 23))),
     "vaccination_inactivated_recent", date(2026, 12, 25)),
    (ScreeningAnswers(risk_exposures=(RiskExposure(
        RiskExposureKind.TRANSFUSION_RECEIVED, date(2026, 8, 27)),)),
     "risk_transfusion_recent", date(2026, 12, 25)),
])
def test_each_area_computes_its_exact_eligible_date(
        answers: ScreeningAnswers, code: str, eligible_on: date) -> None:
    result = outcome(answers)
    assert result.rule_codes == (code,) and result.earliest_eligible_on == eligible_on


def test_earliest_date_is_the_latest_temporary_finding() -> None:
    result = outcome(ScreeningAnswers(
        tattoo_on=date(2026, 9, 1),
        medications=(MedicationUse(MedicationClass.ANTIBIOTIC, date(2026, 12, 20)),)))
    assert set(result.rule_codes) == {"tattoo_recent", "medication_antibiotic_washout"}
    assert result.earliest_eligible_on == date(2026, 12, 30)


def test_permanent_finding_dominates_temporary_ones() -> None:
    result = outcome(ScreeningAnswers(
        tattoo_on=date(2026, 12, 1),
        risk_exposures=(RiskExposure(RiskExposureKind.ORGAN_TRANSPLANT, date(2020, 5, 1)),)))
    assert result.permanent and not result.eligible
    assert result.earliest_eligible_on is None and result.reassess_on is None
    assert set(result.rule_codes) == {"tattoo_recent", "risk_organ_transplant"}


def test_open_ended_findings_reassess_after_review_period() -> None:
    pregnant = outcome(ScreeningAnswers(pregnant=True))
    assert pregnant.rule_codes == ("pregnancy_current",)
    assert pregnant.earliest_eligible_on is None
    assert pregnant.reassess_on == date(2027, 1, 21)  # ON + 28 review days
    assert pregnant.findings[0].eligible_on is None
    # A dated finding running past the review date pushes reassessment out.
    both = outcome(ScreeningAnswers(pregnant=True, tattoo_on=date(2026, 12, 1)))
    assert both.reassess_on == date(2027, 3, 31) and both.earliest_eligible_on is None
    feeding = outcome(ScreeningAnswers(breastfeeding=True))
    assert feeding.rule_codes == ("breastfeeding_current",)
    assert feeding.reassess_on == date(2027, 1, 21)


def test_repeated_medication_and_exposure_answers_merge_to_latest() -> None:
    result = outcome(ScreeningAnswers(
        medications=(
            MedicationUse(MedicationClass.ANTIBIOTIC, date(2026, 12, 1)),
            MedicationUse(MedicationClass.ANTIBIOTIC, date(2026, 12, 20)),
            MedicationUse(MedicationClass.ANTICOAGULANT, date(2026, 12, 1)),
            MedicationUse(MedicationClass.ANTICOAGULANT, still_taking=True)),
        risk_exposures=(
            RiskExposure(RiskExposureKind.NEEDLESTICK_INJURY, date(2026, 9, 1)),
            RiskExposure(RiskExposureKind.NEEDLESTICK_INJURY, date(2026, 12, 1)))))
    assert result.rule_codes == (
        "medication_antibiotic_washout", "medication_anticoagulant_washout",
        "risk_needlestick_recent")
    by_code = {finding.rule_code: finding for finding in result.findings}
    assert by_code["medication_antibiotic_washout"].eligible_on == date(2026, 12, 27)
    assert by_code["medication_anticoagulant_washout"].eligible_on is None
    assert by_code["risk_needlestick_recent"].anchor_on == date(2026, 12, 1)
    assert result.earliest_eligible_on is None  # still taking: open-ended


def test_answers_payload_round_trips_every_field() -> None:
    answers = ScreeningAnswers(
        malaria_returned_on=date(2026, 10, 1), malaria_region="Ghana",
        medications=(MedicationUse(MedicationClass.ANTIBIOTIC, date(2026, 12, 20)),
                     MedicationUse(MedicationClass.FINASTERIDE, still_taking=True)),
        tattoo_on=date(2026, 9, 1), piercing_on=date(2026, 9, 2),
        surgery=DatedAnswer("minor", date(2026, 11, 1)), delivered_on=date(2026, 7, 1),
        breastfeeding_ended_on=date(2026, 12, 10),
        illness=DatedAnswer("fever", date(2026, 12, 15)),
        vaccination=DatedAnswer("live", date(2026, 12, 1)),
        risk_exposures=(RiskExposure(RiskExposureKind.NEEDLESTICK_INJURY, date(2026, 12, 1)),
                        RiskExposure(RiskExposureKind.INJECTING_DRUG_USE)))
    stored = json.loads(json.dumps(answers_payload(answers)))
    assert answers_from_payload(stored) == answers
    assert answers_from_payload(answers_payload(ScreeningAnswers())) == ScreeningAnswers()


@pytest.mark.parametrize("payload", [
    {"medications": {"medication_class": "antibiotic"}},
    {"risk_exposures": "needlestick_injury"},
])
def test_answers_payload_rejects_non_list_collections(payload: dict) -> None:
    refused("screening_payload_invalid", lambda: answers_from_payload(payload))


def test_undated_rules_cannot_produce_an_eligible_date() -> None:
    permanent_rule = rule_for("risk_exposure", "injecting_drug_use")
    assert permanent_rule.code == "risk_injecting_drug_use"
    refused("undated_deferral_rule",
            lambda: eligible_date(permanent_rule, date(2026, 12, 24)))
    open_ended = rule_for("pregnancy", "current")
    refused("undated_deferral_rule", lambda: eligible_date(open_ended, ON))
