"""Donor screening deferral evaluation.

Answer records live in veinline.deferral_answers and the rule
catalogue in veinline.deferral_catalogue; both are re-exported
here."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TypeVar

from veinline.deferral_answers import (
    DatedAnswer,
    MedicationUse,
    RiskExposure,
    ScreeningAnswers,
    validate_answers,
)
from veinline.deferral_catalogue import (
    CATALOGUE_VERSION,
    QUESTIONS,
    REVIEW_DAYS,
    RULES,
    DeferralRule,
    IllnessKind,
    MedicationClass,
    RiskExposureKind,
    ScreeningQuestion,
    SurgeryKind,
    VaccinationKind,
    eligible_date,
    rule_for,
)
from veinline.deferrals import DeferralKind
from veinline.failures import reject
from veinline.records import render_values

__all__ = [
    "CATALOGUE_VERSION",
    "QUESTIONS",
    "REVIEW_DAYS",
    "RULES",
    "DatedAnswer",
    "DeferralRule",
    "IllnessKind",
    "MedicationClass",
    "MedicationUse",
    "RiskExposure",
    "RiskExposureKind",
    "ScreeningAnswers",
    "ScreeningFinding",
    "ScreeningOutcome",
    "ScreeningQuestion",
    "SurgeryKind",
    "VaccinationKind",
    "answers_from_payload",
    "answers_payload",
    "eligible_date",
    "evaluate_screening",
    "rule_for",
    "validate_answers",
]

ItemT = TypeVar("ItemT")
KeyT = TypeVar("KeyT")




@dataclass(frozen=True)
class ScreeningFinding:
    """One rule the answers triggered, with its computed dates.

    ``eligible_on`` is None for permanent findings and for open-ended
    temporary ones (pregnancy, breastfeeding, medication still being
    taken); ``kind`` tells those apart. ``anchor_on`` is the answer
    date the duration ran from, None when there is no such date.
    """

    rule_code: str
    kind: DeferralKind
    anchor_on: date | None
    eligible_on: date | None
    detail: str


@dataclass(frozen=True)
class ScreeningOutcome:
    screened_on: date
    eligible: bool
    permanent: bool
    earliest_eligible_on: date | None
    reassess_on: date | None
    findings: tuple[ScreeningFinding, ...]
    catalogue_version: str = CATALOGUE_VERSION

    @property
    def rule_codes(self) -> tuple[str, ...]:
        return tuple(finding.rule_code for finding in self.findings)


def _dated(findings: list[ScreeningFinding], rule: DeferralRule, anchor: date,
           on: date, detail: str) -> None:
    eligible_on = eligible_date(rule, anchor)
    if on < eligible_on:
        findings.append(ScreeningFinding(rule.code, rule.kind, anchor, eligible_on, detail))


def _undated(findings: list[ScreeningFinding], rule: DeferralRule,
             anchor: date | None, detail: str) -> None:
    findings.append(ScreeningFinding(rule.code, rule.kind, anchor, None, detail))


def _latest_by(items: tuple[ItemT, ...], key: Callable[[ItemT], KeyT],
               rank: Callable[[ItemT], tuple[bool, date]]) -> tuple[ItemT, ...]:
    """One entry per key, keeping the highest-ranked repeat."""
    merged: dict[KeyT, ItemT] = {}
    for item in items:
        current = merged.get(key(item))
        if current is None or rank(item) > rank(current):
            merged[key(item)] = item
    return tuple(merged.values())


def _merged_medications(answers: ScreeningAnswers) -> tuple[MedicationUse, ...]:
    """One entry per class: still taking wins, else the latest dose."""
    return _latest_by(answers.medications, lambda use: use.medication_class,
                      lambda use: (use.still_taking, use.last_taken_on or date.min))


def _merged_exposures(answers: ScreeningAnswers) -> tuple[RiskExposure, ...]:
    """One entry per kind, anchored to the most recent occurrence."""
    return _latest_by(answers.risk_exposures, lambda exposure: exposure.kind,
                      lambda exposure: (False, exposure.occurred_on or date.min))


def _medication_findings(answers: ScreeningAnswers, on: date,
                         findings: list[ScreeningFinding]) -> None:
    for use in _merged_medications(answers):
        rule = rule_for("medication", use.medication_class.value)
        label = use.medication_class.value.replace("_", " ")
        if use.still_taking:
            _undated(findings, rule, None, f"still taking {label}; washout has not started")
        elif use.last_taken_on is not None:
            _dated(findings, rule, use.last_taken_on, on,
                   f"last {label} dose {use.last_taken_on}")


def _exposure_findings(answers: ScreeningAnswers, on: date,
                       findings: list[ScreeningFinding]) -> None:
    for exposure in _merged_exposures(answers):
        rule = rule_for("risk_exposure", exposure.kind.value)
        label = exposure.kind.value.replace("_", " ")
        if rule.kind is DeferralKind.PERMANENT:
            _undated(findings, rule, exposure.occurred_on, f"history of {label}")
        elif exposure.occurred_on is not None:
            _dated(findings, rule, exposure.occurred_on, on, f"{label} on {exposure.occurred_on}")


def _dated_answer(findings: list[ScreeningFinding], question: str,
                  answer: DatedAnswer | None, on: date, wording: str) -> None:
    if answer is not None:
        rule = rule_for(question, answer.kind)
        _dated(findings, rule, answer.on, on, f"{wording} {answer.on}")


def evaluate_screening(answers: ScreeningAnswers, *, on: date) -> ScreeningOutcome:
    """Judge one questionnaire on ``on``; every triggered rule reports.

    The earliest eligible date is the latest temporary finding's date
    (the donor must clear every rule, not just the first). A permanent
    finding, or an open-ended temporary one, leaves no earliest date:
    permanent also leaves no reassess date, while open-ended findings
    reassess after ``REVIEW_DAYS`` or when the dated findings clear,
    whichever is later.
    """
    cleaned = validate_answers(answers, on=on)
    findings: list[ScreeningFinding] = []
    if cleaned.malaria_returned_on is not None:
        _dated(findings, rule_for("malaria_travel"), cleaned.malaria_returned_on, on,
               f"returned from {cleaned.malaria_region} on {cleaned.malaria_returned_on}")
    _medication_findings(cleaned, on, findings)
    for question, anchor in (("tattoo", cleaned.tattoo_on), ("piercing", cleaned.piercing_on)):
        if anchor is not None:
            _dated(findings, rule_for(question), anchor, on, f"{question} on {anchor}")
    _dated_answer(findings, "surgery", cleaned.surgery, on, "surgery on")
    if cleaned.pregnant:
        _undated(findings, rule_for("pregnancy", "current"), None, "currently pregnant")
    if cleaned.delivered_on is not None:
        _dated(findings, rule_for("pregnancy", "delivered"), cleaned.delivered_on, on,
               f"delivered on {cleaned.delivered_on}")
    if cleaned.breastfeeding:
        _undated(findings, rule_for("breastfeeding", "current"), None,
                 "currently breastfeeding")
    if cleaned.breastfeeding_ended_on is not None:
        _dated(findings, rule_for("breastfeeding", "ended"), cleaned.breastfeeding_ended_on,
               on, f"breastfeeding ended {cleaned.breastfeeding_ended_on}")
    _dated_answer(findings, "illness", cleaned.illness, on, "recovered on")
    _dated_answer(findings, "vaccination", cleaned.vaccination, on, "vaccinated on")
    _exposure_findings(cleaned, on, findings)
    return _outcome(on, tuple(findings))


def _outcome(on: date, findings: tuple[ScreeningFinding, ...]) -> ScreeningOutcome:
    permanent = any(f.kind is DeferralKind.PERMANENT for f in findings)
    dated = [f.eligible_on for f in findings if f.eligible_on is not None]
    open_ended = any(f.kind is DeferralKind.TEMPORARY and f.eligible_on is None
                     for f in findings)
    if not findings:
        return ScreeningOutcome(on, True, False, on, None, findings)
    if permanent:
        return ScreeningOutcome(on, False, True, None, None, findings)
    if open_ended:
        review = max([on + timedelta(days=REVIEW_DAYS), *dated])
        return ScreeningOutcome(on, False, False, None, review, findings)
    earliest = max(dated)
    return ScreeningOutcome(on, False, False, earliest, earliest, findings)


def answers_payload(answers: ScreeningAnswers) -> dict[str, object]:
    """JSON-ready form of one questionnaire, for storage and display."""
    return render_values(answers)


def _payload_date(value: object) -> date | None:
    return date.fromisoformat(str(value)) if value else None


def _payload_dated(value: object) -> DatedAnswer | None:
    if not isinstance(value, dict):
        return None
    return DatedAnswer(str(value["kind"]), date.fromisoformat(str(value["on"])))


def answers_from_payload(payload: dict[str, object]) -> ScreeningAnswers:
    """Rebuild answers from ``answers_payload`` output (stored JSON)."""
    medications = payload.get("medications") or []
    exposures = payload.get("risk_exposures") or []
    if not isinstance(medications, list) or not isinstance(exposures, list):
        reject("stored screening answers are malformed", "screening_payload_invalid")
    return ScreeningAnswers(
        malaria_returned_on=_payload_date(payload.get("malaria_returned_on")),
        malaria_region=str(payload.get("malaria_region") or ""),
        medications=tuple(
            MedicationUse(MedicationClass.parse(str(item["medication_class"])),
                          _payload_date(item.get("last_taken_on")),
                          bool(item.get("still_taking")))
            for item in medications if isinstance(item, dict)),
        tattoo_on=_payload_date(payload.get("tattoo_on")),
        piercing_on=_payload_date(payload.get("piercing_on")),
        surgery=_payload_dated(payload.get("surgery")),
        pregnant=bool(payload.get("pregnant")),
        delivered_on=_payload_date(payload.get("delivered_on")),
        breastfeeding=bool(payload.get("breastfeeding")),
        breastfeeding_ended_on=_payload_date(payload.get("breastfeeding_ended_on")),
        illness=_payload_dated(payload.get("illness")),
        vaccination=_payload_dated(payload.get("vaccination")),
        risk_exposures=tuple(
            RiskExposure(RiskExposureKind.parse(str(item["kind"])),
                         _payload_date(item.get("occurred_on")))
            for item in exposures if isinstance(item, dict)),
    )
