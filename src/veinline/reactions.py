"""Transfusion reaction workup assessment and records.

Imputability and the workup checklist live in
veinline.reactions_imputability; donor reactions in
veinline.reactions_donor and grading in veinline.reactions_grading.
All are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.failures import reject
from veinline.reactions_donor import (
    FOLLOW_UP_DUE_AFTER_DAYS,
    DonorReaction,
    ReactionSeverity,
    ReactionType,
    validate_reaction,
)
from veinline.reactions_grading import (
    EVIDENCE_CODES,
    REPORTING_DEADLINE_HOURS,
    VITAL_THRESHOLDS,
    GradeAssessment,
    ReportingDeadlines,
    SeverityGrade,
    TransfusionReactionType,
    VitalDelta,
    VitalSigns,
    analyse_vitals,
    grade_reaction,
    normalise_evidence,
    reporting_deadlines,
)
from veinline.timeutil import require_aware
from veinline.validation import (
    normalise_codes,
    require_identifier,
    require_optional_identifier,
    require_text,
)

__all__ = [
    "EVIDENCE_CODES", "FOLLOW_UP_DUE_AFTER_DAYS", "ONSET_WINDOW_MINUTES",
    "REPORTING_DEADLINE_HOURS", "VITAL_THRESHOLDS", "WORKUP_TESTS", "AlternativeCause",
    "DonorReaction", "GradeAssessment", "ImputabilityAssessment", "ImputabilityLevel",
    "LungDiscrimination", "ReactionSeverity", "ReactionType", "ReportingDeadlines",
    "SeverityGrade", "TransfusionReaction", "TransfusionReactionType", "VitalDelta", "VitalSigns",
    "WorkupAssessment", "WorkupItem", "analyse_vitals", "assess_imputability", "assess_workup",
    "discriminate_trali_taco", "grade_reaction", "normalise_evidence", "normalise_tests",
    "reporting_deadlines", "required_workup", "validate_reaction", "validate_transfusion_reaction",
]



from veinline.reactions_imputability import (
    _CORE_WORKUP,
    _TYPE_WORKUP,
    ONSET_WINDOW_MINUTES,
    WORKUP_TESTS,
    AlternativeCause,
    ImputabilityAssessment,
    ImputabilityLevel,
    assess_imputability,
)

__all__ = [
    "ONSET_WINDOW_MINUTES",
    "WORKUP_TESTS",
    "AlternativeCause",
    "ImputabilityAssessment",
    "ImputabilityLevel",
    "LungDiscrimination",
    "TransfusionReaction",
    "WorkupAssessment",
    "WorkupItem",
    "assess_imputability",
    "assess_workup",
    "discriminate_trali_taco",
    "normalise_tests",
    "required_workup",
    "validate_transfusion_reaction",
]

def required_workup(kind: TransfusionReactionType) -> tuple[str, ...]:
    return _CORE_WORKUP + _TYPE_WORKUP[kind]


def normalise_tests(codes: tuple[str, ...]) -> tuple[str, ...]:
    return normalise_codes(codes, WORKUP_TESTS, "workup test")


@dataclass(frozen=True)
class WorkupAssessment:
    required: tuple[str, ...]
    completed: tuple[str, ...]
    missing: tuple[str, ...]
    completion: Fraction

    @property
    def complete(self) -> bool:
        return not self.missing


def assess_workup(kind: TransfusionReactionType,
                  completed: tuple[str, ...]) -> WorkupAssessment:
    """Checklist completeness; extra tests done do not mask missing ones."""
    required = required_workup(kind)
    done = normalise_tests(completed)
    done_required = tuple(test for test in required if test in done)
    missing = tuple(test for test in required if test not in done)
    return WorkupAssessment(required, done_required, missing,
                            Fraction(len(done_required), len(required)))


@dataclass(frozen=True)
class LungDiscrimination:
    """TRALI vs TACO: exact points per side and the verdict they give."""

    trali_points: int
    taco_points: int
    trali_reasons: tuple[str, ...]
    taco_reasons: tuple[str, ...]
    verdict: str  # trali, taco, both_possible, or indeterminate


def discriminate_trali_taco(*, onset_minutes: int, evidence: tuple[str, ...],
                            delta: VitalDelta) -> LungDiscrimination:
    """Score TRALI against TACO; a margin of 2 decides, else unresolved.

    Infiltrates/donor antibody (TRALI) and fluid overload/raised BNP/
    diuretic response (TACO) score 2; supporting signs score 1. Onset
    inside 6h favours TRALI, 6-12h favours TACO. Both sides at 4+
    without a margin is ``both_possible`` (they can coexist), never a
    coin flip.
    """
    scored = normalise_evidence(evidence)
    trali = [("bilateral_infiltrates", 2), ("donor_antibody_positive", 2),
             ("bnp_normal", 1)]
    taco = [("fluid_overload", 2), ("bnp_elevated", 2), ("diuretic_response", 2),
            ("raised_jvp", 1), ("cardiomegaly", 1)]
    trali_hits = [(code, pts) for code, pts in trali if code in scored]
    taco_hits = [(code, pts) for code, pts in taco if code in scored]
    trali_hits += [(flag, 1) for flag in ("hypoxia", "hypotension", "fever")
                   if flag in delta.flags]
    if "hypertension" in delta.flags:
        taco_hits.append(("hypertension", 1))
    if 0 <= onset_minutes <= ONSET_WINDOW_MINUTES[TransfusionReactionType.TRALI]:
        trali_hits.append(("onset_within_6h", 1))
    elif onset_minutes <= ONSET_WINDOW_MINUTES[TransfusionReactionType.TACO]:
        taco_hits.append(("onset_6_to_12h", 1))
    trali_points = sum(pts for _, pts in trali_hits)
    taco_points = sum(pts for _, pts in taco_hits)
    margin = 2
    if trali_points - taco_points >= margin:
        verdict = "trali"
    elif taco_points - trali_points >= margin:
        verdict = "taco"
    elif trali_points >= margin * margin and taco_points >= margin * margin:
        verdict = "both_possible"
    else:
        verdict = "indeterminate"
    return LungDiscrimination(trali_points, taco_points,
                              tuple(code for code, _ in trali_hits),
                              tuple(code for code, _ in taco_hits), verdict)


@dataclass(frozen=True)
class TransfusionReaction:
    """One recipient reaction workup, mirroring ``transfusion_reactions``.

    Grade and imputability are derived by the store from evidence and
    vitals at report time and stored, so later evidence edits (there
    are none: workup items only append) cannot rewrite the verdict.
    """

    reaction_id: str
    patient_ref: str
    unit_id: str
    reaction_type: TransfusionReactionType
    onset_at: datetime
    reported_at: datetime
    onset_minutes: int
    grade: SeverityGrade
    imputability: ImputabilityLevel
    alternative_cause: AlternativeCause
    symptoms: str
    evidence: tuple[str, ...] = ()
    transfusion_id: str | None = None
    notes: str = ""
    recorded_by: str = ""


@dataclass(frozen=True)
class WorkupItem:
    """One completed checklist test, mirroring ``reaction_workup_items``."""

    reaction_id: str
    test_code: str
    completed_at: datetime
    result: str = ""


def validate_transfusion_reaction(reaction: TransfusionReaction, *,
                                  now: datetime) -> TransfusionReaction:
    """Return a normalised reaction, refusing inconsistent records."""
    require_identifier(reaction.reaction_id, "reaction_id")
    require_identifier(reaction.patient_ref, "patient_ref")
    require_identifier(reaction.unit_id, "unit_id")
    require_optional_identifier(reaction.transfusion_id, "transfusion_id")
    symptoms = require_text(reaction.symptoms, "symptoms")
    require_aware(reaction.onset_at, message="onset_at must carry a timezone")
    require_aware(reaction.reported_at, message="reported_at must carry a timezone")
    if reaction.reported_at < reaction.onset_at:
        reject("reported_at cannot be before onset_at", "reported_before_onset")
    if reaction.reported_at > now:
        reject(f"reported_at {reaction.reported_at.isoformat()} is in the future",
               "future_reported_at")
    if reaction.onset_minutes < 0:
        reject("onset_minutes cannot be negative", "negative_onset_minutes")
    return replace(reaction, reaction_id=reaction.reaction_id.strip(),
                   patient_ref=reaction.patient_ref.strip(),
                   unit_id=reaction.unit_id.strip(), symptoms=symptoms,
                   evidence=normalise_evidence(reaction.evidence),
                   notes=reaction.notes.strip(), recorded_by=reaction.recorded_by.strip())
