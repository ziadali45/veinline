"""Deferral rules engine: the donor screening questionnaire.

Screening is a structured questionnaire, not free text. Each answer
names what happened and the date it anchors to (return from travel,
last dose, procedure, recovery); the versioned rule catalogue below
turns an answer into a deferral kind and a duration, so the earliest
eligible date is computed, never typed by hand. A temporary rule bars
donation strictly before ``anchor + duration``: on that date itself
the donor may be reassessed, matching ``DonorDeferral.is_active_on``.

Three answers are open-ended because no honest date exists yet --
currently pregnant, currently breastfeeding, still taking a deferred
medication. They defer temporarily with no eligible date and a review
date instead, so the donor is re-screened rather than forgotten.
Permanent rules dominate: one permanent finding means no earliest
date however short the temporary findings beside it are.

Durations are this service's conservative policy defaults, held in
one catalogue so a policy change is one reviewed edit plus a version
bump; every recorded screening keeps the catalogue version it was
judged under.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from veinline.deferrals import DeferralKind
from veinline.validation import ParseableEnum

CATALOGUE_VERSION = "2026.1"
# Open-ended temporary findings are reviewed, not left standing: the
# derived deferral runs to this many days after screening unless a
# dated finding already runs longer.
REVIEW_DAYS = 28


class MedicationClass(ParseableEnum):
    ANTIBIOTIC = "antibiotic"
    ANTICOAGULANT = "anticoagulant"
    ANTIPLATELET = "antiplatelet"
    ISOTRETINOIN = "isotretinoin"
    FINASTERIDE = "finasteride"
    DUTASTERIDE = "dutasteride"
    ACITRETIN = "acitretin"
    IMMUNOSUPPRESSANT = "immunosuppressant"


class SurgeryKind(ParseableEnum):
    MAJOR = "major"
    MINOR = "minor"
    DENTAL_EXTRACTION = "dental_extraction"


class IllnessKind(ParseableEnum):
    FEVER = "fever"
    GASTROENTERITIS = "gastroenteritis"
    RESPIRATORY_INFECTION = "respiratory_infection"
    MALARIA_EPISODE = "malaria_episode"


class VaccinationKind(ParseableEnum):
    LIVE = "live"
    INACTIVATED = "inactivated"


class RiskExposureKind(ParseableEnum):
    SEXUAL_RISK_EXPOSURE = "sexual_risk_exposure"
    NEEDLESTICK_INJURY = "needlestick_injury"
    TRANSFUSION_RECEIVED = "transfusion_received"
    HOUSEHOLD_HEPATITIS_CONTACT = "household_hepatitis_contact"
    INJECTING_DRUG_USE = "injecting_drug_use"
    ORGAN_TRANSPLANT = "organ_transplant"


@dataclass(frozen=True)
class ScreeningQuestion:
    question_id: str
    prompt: str
    answer_hint: str


QUESTIONS: tuple[ScreeningQuestion, ...] = (
    ScreeningQuestion("malaria_travel",
                      "Have you travelled to a malaria-risk region?",
                      "region and return date"),
    ScreeningQuestion("medication",
                      "Are you taking, or have you recently taken, deferred medication?",
                      "medication class and last-dose date, or still taking"),
    ScreeningQuestion("tattoo", "Have you had a tattoo?", "date of the tattoo"),
    ScreeningQuestion("piercing", "Have you had a piercing?", "date of the piercing"),
    ScreeningQuestion("surgery", "Have you had surgery or a dental extraction?",
                      "kind (major, minor, dental_extraction) and date"),
    ScreeningQuestion("pregnancy", "Are you pregnant, or have you recently delivered?",
                      "currently pregnant, or delivery date"),
    ScreeningQuestion("breastfeeding", "Are you breastfeeding, or have you recently stopped?",
                      "currently breastfeeding, or date breastfeeding ended"),
    ScreeningQuestion("illness", "Have you recently been ill?",
                      "kind and recovery date"),
    ScreeningQuestion("vaccination", "Have you recently been vaccinated?",
                      "kind (live, inactivated) and vaccination date"),
    ScreeningQuestion("risk_exposure",
                      "Have you had a risk exposure (needlestick, transfusion, "
                      "sexual risk, hepatitis contact, injecting drug use, transplant)?",
                      "kind and date; permanent kinds need no date"),
)


@dataclass(frozen=True)
class DeferralRule:
    """One catalogue rule: what it defers, for how long, and why.

    ``duration_days`` is None for permanent rules and for the
    open-ended temporary rules whose end date is not known yet; the
    ``kind`` tells the two apart. ``subject`` distinguishes rules
    sharing a question (a medication class, a surgery kind).
    """

    code: str
    question_id: str
    subject: str
    kind: DeferralKind
    duration_days: int | None
    summary: str


def _temporary(code: str, question: str, subject: str, days: int, summary: str) -> DeferralRule:
    return DeferralRule(code, question, subject, DeferralKind.TEMPORARY, days, summary)


def _open_ended(code: str, question: str, subject: str, summary: str) -> DeferralRule:
    return DeferralRule(code, question, subject, DeferralKind.TEMPORARY, None, summary)


def _permanent(code: str, subject: str, summary: str) -> DeferralRule:
    return DeferralRule(code, "risk_exposure", subject, DeferralKind.PERMANENT, None, summary)


RULES: tuple[DeferralRule, ...] = (
    _temporary("malaria_travel_recent", "malaria_travel", "", 90,
               "90 days after returning from a malaria-risk region"),
    _temporary("medication_antibiotic_washout", "medication", "antibiotic", 7,
               "7 days after the last antibiotic dose"),
    _temporary("medication_anticoagulant_washout", "medication", "anticoagulant", 30,
               "30 days after the last anticoagulant dose"),
    _temporary("medication_antiplatelet_washout", "medication", "antiplatelet", 14,
               "14 days after the last antiplatelet dose"),
    _temporary("medication_isotretinoin_washout", "medication", "isotretinoin", 30,
               "30 days after the last isotretinoin dose"),
    _temporary("medication_finasteride_washout", "medication", "finasteride", 30,
               "30 days after the last finasteride dose"),
    _temporary("medication_dutasteride_washout", "medication", "dutasteride", 180,
               "180 days after the last dutasteride dose"),
    _temporary("medication_acitretin_washout", "medication", "acitretin", 1095,
               "3 years after the last acitretin dose"),
    _temporary("medication_immunosuppressant_washout", "medication", "immunosuppressant", 90,
               "90 days after the last immunosuppressant dose"),
    _temporary("tattoo_recent", "tattoo", "", 120, "120 days after a tattoo"),
    _temporary("piercing_recent", "piercing", "", 120, "120 days after a piercing"),
    _temporary("surgery_major_recent", "surgery", "major", 180,
               "180 days after major surgery"),
    _temporary("surgery_minor_recent", "surgery", "minor", 30, "30 days after minor surgery"),
    _temporary("surgery_dental_extraction_recent", "surgery", "dental_extraction", 7,
               "7 days after a dental extraction"),
    _open_ended("pregnancy_current", "pregnancy", "current",
                "deferred while pregnant; re-screen after delivery"),
    _temporary("recent_delivery", "pregnancy", "delivered", 182,
               "182 days after delivery"),
    _open_ended("breastfeeding_current", "breastfeeding", "current",
                "deferred while breastfeeding; re-screen after weaning"),
    _temporary("breastfeeding_recently_ended", "breastfeeding", "ended", 28,
               "28 days after breastfeeding ended"),
    _temporary("illness_fever_recent", "illness", "fever", 14,
               "14 days after recovering from a fever"),
    _temporary("illness_gastroenteritis_recent", "illness", "gastroenteritis", 28,
               "28 days after recovering from gastroenteritis"),
    _temporary("illness_respiratory_infection_recent", "illness", "respiratory_infection", 14,
               "14 days after recovering from a respiratory infection"),
    _temporary("illness_malaria_episode_recent", "illness", "malaria_episode", 1095,
               "3 years after recovering from malaria"),
    _temporary("vaccination_live_recent", "vaccination", "live", 28,
               "28 days after a live vaccine"),
    _temporary("vaccination_inactivated_recent", "vaccination", "inactivated", 2,
               "2 days after an inactivated vaccine"),
    _temporary("risk_sexual_exposure_recent", "risk_exposure", "sexual_risk_exposure", 90,
               "90 days after a sexual risk exposure"),
    _temporary("risk_needlestick_recent", "risk_exposure", "needlestick_injury", 90,
               "90 days after a needlestick injury"),
    _temporary("risk_transfusion_recent", "risk_exposure", "transfusion_received", 120,
               "120 days after receiving a transfusion"),
    _temporary("risk_hepatitis_contact_recent", "risk_exposure",
               "household_hepatitis_contact", 90,
               "90 days after household hepatitis contact"),
    _permanent("risk_injecting_drug_use", "injecting_drug_use",
               "permanent deferral for injecting drug use"),
    _permanent("risk_organ_transplant", "organ_transplant",
               "permanent deferral after an organ transplant"),
)

_RULE_INDEX = {(rule.question_id, rule.subject): rule for rule in RULES}


def rule_for(question_id: str, subject: str = "") -> DeferralRule:
    """The catalogue rule for one answer; a miss is a programming error."""
    return _RULE_INDEX[(question_id, subject)]


def eligible_date(rule: DeferralRule, anchor: date) -> date:
    """First date a dated temporary rule no longer bars donation."""
    assert rule.duration_days is not None  # dated rules always carry one
    return anchor + timedelta(days=rule.duration_days)
