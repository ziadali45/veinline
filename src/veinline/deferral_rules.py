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

from dataclasses import dataclass, replace
from datetime import date, timedelta

from veinline.deferrals import DeferralKind
from veinline.failures import reject
from veinline.validation import ParseableEnum, require_text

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


@dataclass(frozen=True)
class MedicationUse:
    medication_class: MedicationClass
    last_taken_on: date | None = None
    still_taking: bool = False


@dataclass(frozen=True)
class DatedAnswer:
    """A kind plus the date it anchors to (surgery, illness, vaccine)."""

    kind: str
    on: date


@dataclass(frozen=True)
class RiskExposure:
    kind: RiskExposureKind
    occurred_on: date | None = None


@dataclass(frozen=True)
class ScreeningAnswers:
    """One completed questionnaire; absent answers mean "no".

    Surgery, illness, and vaccination carry the most recent event of
    their kind as a ``DatedAnswer`` whose ``kind`` is the enum value;
    medication and risk exposures repeat, one entry per class/kind
    the donor reports.
    """

    malaria_returned_on: date | None = None
    malaria_region: str = ""
    medications: tuple[MedicationUse, ...] = ()
    tattoo_on: date | None = None
    piercing_on: date | None = None
    surgery: DatedAnswer | None = None
    pregnant: bool = False
    delivered_on: date | None = None
    breastfeeding: bool = False
    breastfeeding_ended_on: date | None = None
    illness: DatedAnswer | None = None
    vaccination: DatedAnswer | None = None
    risk_exposures: tuple[RiskExposure, ...] = ()


def _require_not_future(anchor: date | None, on: date, field: str) -> None:
    if anchor is not None and anchor > on:
        reject(f"{field} {anchor} is after the screening date {on}",
               "screening_date_in_future")


def _validate_medication(use: MedicationUse, on: date) -> None:
    if use.still_taking and use.last_taken_on is not None:
        reject(f"{use.medication_class.value}: still taking and a last dose cannot both hold",
               "ambiguous_medication_answer")
    if not use.still_taking and use.last_taken_on is None:
        reject(f"{use.medication_class.value}: give a last-dose date or still taking",
               "incomplete_medication_answer")
    _require_not_future(use.last_taken_on, on, "last_taken_on")


def _validate_exposure(exposure: RiskExposure, on: date) -> None:
    rule = rule_for("risk_exposure", exposure.kind.value)
    if rule.kind is DeferralKind.TEMPORARY and exposure.occurred_on is None:
        reject(f"{exposure.kind.value} needs the date it occurred",
               "incomplete_risk_exposure_answer")
    _require_not_future(exposure.occurred_on, on, "occurred_on")


def validate_answers(answers: ScreeningAnswers, *, on: date) -> ScreeningAnswers:
    """Refuse incomplete or contradictory answers; return them cleaned.

    A future anchor date is unusable input, not a deferral: a return
    date next week means the form was misread, and silently deferring
    from it would hide that. Dated answers' kinds are parsed here so
    an unknown kind fails before evaluation, not during it.
    """
    if answers.malaria_returned_on is None and answers.malaria_region.strip():
        reject("malaria region given without a return date", "incomplete_malaria_answer")
    region = answers.malaria_region.strip()
    if answers.malaria_returned_on is not None:
        region = require_text(region, "malaria_region", code="incomplete_malaria_answer",
                              message="malaria travel needs the region visited")
    if answers.pregnant and answers.delivered_on is not None:
        reject("currently pregnant and a delivery date cannot both hold",
               "conflicting_pregnancy_answer")
    if answers.breastfeeding and answers.breastfeeding_ended_on is not None:
        reject("currently breastfeeding and an end date cannot both hold",
               "conflicting_breastfeeding_answer")
    if (answers.delivered_on is not None and answers.breastfeeding_ended_on is not None
            and answers.breastfeeding_ended_on < answers.delivered_on):
        reject("breastfeeding ended before the delivery it followed",
               "breastfeeding_ended_before_delivery")
    for field, anchor in (("malaria_returned_on", answers.malaria_returned_on),
                          ("tattoo_on", answers.tattoo_on), ("piercing_on", answers.piercing_on),
                          ("delivered_on", answers.delivered_on),
                          ("breastfeeding_ended_on", answers.breastfeeding_ended_on)):
        _require_not_future(anchor, on, field)
    for dated, enum_type in ((answers.surgery, SurgeryKind), (answers.illness, IllnessKind),
                             (answers.vaccination, VaccinationKind)):
        if dated is not None:
            enum_type.parse(dated.kind)
            _require_not_future(dated.on, on, "answer date")
    for use in answers.medications:
        _validate_medication(use, on)
    for exposure in answers.risk_exposures:
        _validate_exposure(exposure, on)
    return replace(answers, malaria_region=region)


