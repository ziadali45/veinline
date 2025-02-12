"""Deferral rule catalogue: integrity and exact durations."""

from datetime import date

import pytest

from veinline.deferral_rules import (
    CATALOGUE_VERSION,
    QUESTIONS,
    RULES,
    IllnessKind,
    MedicationClass,
    RiskExposureKind,
    SurgeryKind,
    VaccinationKind,
    eligible_date,
    rule_for,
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
