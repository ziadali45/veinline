"""Donor screening answer records and validation.

Split from veinline.deferral_rules, which keeps evaluation and
payload conversion and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from veinline.deferral_catalogue import (
    IllnessKind,
    MedicationClass,
    RiskExposureKind,
    SurgeryKind,
    VaccinationKind,
    rule_for,
)
from veinline.deferrals import DeferralKind
from veinline.failures import reject
from veinline.validation import require_text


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




