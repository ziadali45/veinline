"""Individual risk assessment questionnaire for donor eligibility.

Exact integer scoring of the yes-answers, score bands, and the
deferral finding a score imposes. Split out of ``eligibility_adv``,
which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.eligibility_finding import AdvFinding, FindingKind, dated_finding
from veinline.eligibility_guards import catalogue_entry, require_not_future
from veinline.failures import reject


@dataclass(frozen=True)
class IraQuestion:
    """One individual-risk-assessment question and its exact weight.

    ``hard_days`` is a floor deferral this answer imposes whatever
    the total score says (None with ``permanent`` for the one answer
    that defers for life); ordinary answers only move the score.
    """

    code: str
    prompt: str
    points: int
    hard_days: int | None = None
    permanent: bool = False


IRA_QUESTIONS: tuple[IraQuestion, ...] = (
    IraQuestion("new_partner_3m", "New sexual partner in the last 3 months", 10),
    IraQuestion("multiple_partners_3m", "More than one partner in the last 3 months", 15),
    IraQuestion("anal_sex_without_condom_3m",
                "Anal sex without a condom in the last 3 months", 25),
    IraQuestion("partner_hiv_positive", "Partner living with HIV", 40, hard_days=90),
    IraQuestion("recent_sti_3m", "Sexually transmitted infection in the last 3 months",
                30, hard_days=90),
    IraQuestion("sex_for_money_or_drugs", "Sex exchanged for money or drugs", 30),
    IraQuestion("injecting_drug_use_ever", "Ever injected non-prescribed drugs", 50,
                permanent=True),
    IraQuestion("partner_injecting_drug_use", "Partner injects non-prescribed drugs", 25),
    IraQuestion("chemsex_3m", "Chemsex in the last 3 months", 20),
    IraQuestion("high_prevalence_region_partner",
                "Partner from a high HIV-prevalence region", 10),
    IraQuestion("non_prescribed_injection_3m",
                "Non-prescribed injection (e.g. steroids) in the last 3 months", 25),
)

_IRA_INDEX = {question.code: question for question in IRA_QUESTIONS}
IRA_MAX_SCORE = sum(question.points for question in IRA_QUESTIONS)
# Score bands: (minimum score, band, deferral days from last exposure).
_IRA_BANDS = ((60, "defer_extended", 182), (30, "defer_standard", 90),
              (10, "enhanced_testing", 0), (0, "standard", 0))


@dataclass(frozen=True)
class IraResult:
    """Exact IRA outcome: integer score, fraction of maximum, band.

    ``deferral_days`` is 0 when the score accepts (standard or
    enhanced testing), a positive window from the last exposure when
    it defers, and None when a permanent answer was given.
    """

    score: int
    max_score: int
    score_fraction: Fraction
    band: str
    contributing: tuple[str, ...]
    deferral_days: int | None


def score_ira(answers: tuple[str, ...]) -> IraResult:
    """Score the yes-answers; unknown codes refuse, repeats count once."""
    chosen: list[IraQuestion] = []
    for answer in answers:
        question = catalogue_entry(_IRA_INDEX, answer, "IRA answer", "unknown_ira_answer")
        if question not in chosen:
            chosen.append(question)
    score = sum(question.points for question in chosen)
    band, band_days = next((name, days) for minimum, name, days in _IRA_BANDS
                           if score >= minimum)
    contributing = tuple(question.code for question in sorted(
        chosen, key=lambda question: (-question.points, question.code)))
    if any(question.permanent for question in chosen):
        return IraResult(score, IRA_MAX_SCORE, Fraction(score, IRA_MAX_SCORE),
                         "permanent", contributing, None)
    hard_days = max((question.hard_days or 0 for question in chosen), default=0)
    return IraResult(score, IRA_MAX_SCORE, Fraction(score, IRA_MAX_SCORE), band,
                     contributing, max(band_days, hard_days))


def ira_findings(answers: tuple[str, ...], last_exposure_on: date | None, *,
                 on: date) -> tuple[IraResult, tuple[AdvFinding, ...]]:
    """Score plus the deferral finding that score imposes, if any.

    A deferring score anchors to the last exposure date; without one
    the answer set is incomplete input, not a deferral from today,
    because inventing the anchor would invent the eligible date.
    """
    result = score_ira(answers)
    require_not_future(last_exposure_on, on, "last_exposure_on")
    if result.deferral_days is None:
        return result, (AdvFinding(
            "ira_injecting_drug_use", "risk_assessment", FindingKind.PERMANENT,
            last_exposure_on, None,
            f"IRA score {result.score}/{result.max_score}; injecting drug use "
            "defers permanently"),)
    if result.deferral_days == 0:
        return result, ()
    if last_exposure_on is None:
        reject(f"IRA score {result.score} defers; give the last exposure date",
               "incomplete_ira_answer")
    finding = dated_finding("ira_risk_score", "risk_assessment", last_exposure_on,
                     result.deferral_days, on=on,
                     detail=f"IRA score {result.score}/{result.max_score} "
                     f"({result.band}); {result.deferral_days} days from last "
                     f"exposure {last_exposure_on}")
    return result, (finding,) if finding is not None else ()
