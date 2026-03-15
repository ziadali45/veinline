"""Advanced donor eligibility: exact deferral windows, one decision.

The deeper bench beside ``donors``/``deferral_rules``: a named-drug
database, malaria travel by region and stay, tattoo/piercing setting,
pregnancy/breastfeeding outcome, cardiovascular criteria, and an
individual risk assessment questionnaire with exact scoring. Windows
are whole days from a named anchor; a dated finding bars donation
strictly before ``anchor + days``. Permanent findings dominate;
open-ended ones (pregnant now, drug still taken) carry a review date
instead of an earliest date. Durations are conservative policy
defaults in the area catalogues (``eligibility_medication``,
``eligibility_travel``, ``eligibility_screening``,
``eligibility_cardio``, ``eligibility_ira``, sharing
``eligibility_finding``); this module keeps the one decision and
re-exports the area names, and assessments keep the catalogue version.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from veinline.eligibility_cardio import (
    ATHLETE_PULSE_MINIMUM,
    DIASTOLIC_ACCEPT,
    PULSE_ACCEPT,
    SEVERE_DIASTOLIC,
    SEVERE_SYSTOLIC,
    SYSTOLIC_ACCEPT,
    CardioInput,
    cardio_findings,
)
from veinline.eligibility_finding import AdvFinding, FindingKind
from veinline.eligibility_ira import (
    IRA_MAX_SCORE,
    IRA_QUESTIONS,
    IraQuestion,
    IraResult,
    ira_findings,
    score_ira,
)
from veinline.eligibility_medication import (
    MEDICATIONS,
    Medication,
    MedicationUseAdv,
    medication_by_code,
    medication_findings,
    medications_in_category,
)
from veinline.eligibility_screening import (
    BODY_ART_DEFERRAL_DAYS,
    DELIVERY_DEFERRAL_DAYS,
    WEANING_DEFERRAL_DAYS,
    BodyArtInput,
    BodyArtKind,
    ReproductiveInput,
    body_art_deferral_days,
    body_art_findings,
    reproductive_findings,
)
from veinline.eligibility_travel import (
    FEVER_AFTER_TRAVEL_DAYS,
    INCOMPLETE_PROPHYLAXIS_DAYS,
    TRAVEL_REGIONS,
    MalariaRisk,
    TravelInput,
    TravelRegion,
    travel_deferral_days,
    travel_findings,
    travel_region_by_code,
)
from veinline.validation import ParseableEnum

CATALOGUE_VERSION = "2026.1"
# Open-ended findings are reviewed, not left standing.
REVIEW_DAYS = 28

__all__ = [
    "ATHLETE_PULSE_MINIMUM",
    "BODY_ART_DEFERRAL_DAYS",
    "CATALOGUE_VERSION",
    "DELIVERY_DEFERRAL_DAYS",
    "DIASTOLIC_ACCEPT",
    "FEVER_AFTER_TRAVEL_DAYS",
    "INCOMPLETE_PROPHYLAXIS_DAYS",
    "IRA_MAX_SCORE",
    "IRA_QUESTIONS",
    "MEDICATIONS",
    "PULSE_ACCEPT",
    "REVIEW_DAYS",
    "SEVERE_DIASTOLIC",
    "SEVERE_SYSTOLIC",
    "SYSTOLIC_ACCEPT",
    "TRAVEL_REGIONS",
    "WEANING_DEFERRAL_DAYS",
    "AdvDecision",
    "AdvDecisionKind",
    "AdvFinding",
    "AdvInput",
    "BodyArtInput",
    "BodyArtKind",
    "CardioInput",
    "FindingKind",
    "IraQuestion",
    "IraResult",
    "MalariaRisk",
    "Medication",
    "MedicationUseAdv",
    "ReproductiveInput",
    "TravelInput",
    "TravelRegion",
    "assess_adv",
    "body_art_deferral_days",
    "body_art_findings",
    "cardio_findings",
    "ira_findings",
    "medication_by_code",
    "medication_findings",
    "medications_in_category",
    "reproductive_findings",
    "score_ira",
    "travel_deferral_days",
    "travel_findings",
    "travel_region_by_code",
]



class AdvDecisionKind(ParseableEnum):
    ELIGIBLE = "eligible"
    DEFERRED_TEMPORARY = "deferred_temporary"
    DEFERRED_PERMANENT = "deferred_permanent"
    REVIEW_REQUIRED = "review_required"


@dataclass(frozen=True)
class AdvInput:
    """Every advanced-eligibility fact set for one assessment.

    Absent sections mean "nothing to declare" in that area; the IRA
    answer set is the yes-answers only. ``for_platelets`` switches on
    the platelet-only medication windows.
    """

    medications: tuple[MedicationUseAdv, ...] = ()
    travel: tuple[TravelInput, ...] = ()
    body_art: tuple[BodyArtInput, ...] = ()
    reproductive: ReproductiveInput = field(default_factory=ReproductiveInput)
    cardio: CardioInput = field(default_factory=CardioInput)
    ira_answers: tuple[str, ...] = ()
    last_exposure_on: date | None = None
    for_platelets: bool = False


@dataclass(frozen=True)
class AdvDecision:
    """One judged assessment: decision, earliest date, every finding.

    ``earliest_eligible_on`` is the first date every dated window has
    cleared (the assessment date itself when eligible now); it is
    None when a permanent or open-ended finding means no such date
    can honestly be named. ``reassess_on`` is when to look again:
    the earliest date for a dated deferral, the review date for an
    open-ended one, None when eligible or permanently deferred.
    """

    assessed_on: date
    decision: AdvDecisionKind
    earliest_eligible_on: date | None
    reassess_on: date | None
    findings: tuple[AdvFinding, ...]
    ira: IraResult
    catalogue_version: str = CATALOGUE_VERSION

    @property
    def eligible(self) -> bool:
        return self.decision is AdvDecisionKind.ELIGIBLE

    @property
    def permanent(self) -> bool:
        return self.decision is AdvDecisionKind.DEFERRED_PERMANENT

    @property
    def finding_codes(self) -> tuple[str, ...]:
        return tuple(finding.code for finding in self.findings)

    def category_counts(self) -> tuple[tuple[str, int], ...]:
        """Finding counts per category, in first-appearance order."""
        counts: dict[str, int] = {}
        for finding in self.findings:
            counts[finding.category] = counts.get(finding.category, 0) + 1
        return tuple(counts.items())


def assess_adv(entry: AdvInput, *, on: date) -> AdvDecision:
    """Judge every area together; the latest window governs.

    Findings never stop at the first failure: staff see the full
    picture and the donor is not sent away repeatedly for one reason
    at a time. Validation refusals from any area abort the whole
    assessment (exit 2 at the CLI), because a misread form must not
    produce a half-judged decision.
    """
    ira, ira_result_findings = ira_findings(entry.ira_answers, entry.last_exposure_on,
                                            on=on)
    findings = (
        medication_findings(entry.medications, on=on, for_platelets=entry.for_platelets)
        + travel_findings(entry.travel, on=on)
        + body_art_findings(entry.body_art, on=on)
        + reproductive_findings(entry.reproductive, on=on)
        + cardio_findings(entry.cardio, on=on)
        + ira_result_findings)
    dated = [finding.eligible_on for finding in findings
             if finding.eligible_on is not None]
    if any(finding.kind is FindingKind.PERMANENT for finding in findings):
        return AdvDecision(on, AdvDecisionKind.DEFERRED_PERMANENT, None, None,
                           findings, ira)
    if any(finding.kind is FindingKind.OPEN_ENDED for finding in findings):
        review = max([on + timedelta(days=REVIEW_DAYS), *dated])
        return AdvDecision(on, AdvDecisionKind.REVIEW_REQUIRED, None, review,
                           findings, ira)
    if dated:
        earliest = max(dated)
        return AdvDecision(on, AdvDecisionKind.DEFERRED_TEMPORARY, earliest,
                           earliest, findings, ira)
    return AdvDecision(on, AdvDecisionKind.ELIGIBLE, on, None, findings, ira)
