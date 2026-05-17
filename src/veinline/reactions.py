"""Transfusion reaction workups and donor-reaction re-exports.

A recipient reacts to a unit, and the workup grades severity, assesses
imputability, checks the lab checklist, and sets reporting deadlines.
Thresholds are exact integers so a grade never turns on float rounding.
Donor reactions live in ``veinline.reactions_donor`` and grading in
``veinline.reactions_grading``; both are re-exported here.
"""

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
    ParseableEnum,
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


class AlternativeCause(ParseableEnum):
    NONE = "none"
    POSSIBLE = "possible"
    DEFINITE = "definite"


class ImputabilityLevel(ParseableEnum):
    DEFINITE = "definite"
    PROBABLE = "probable"
    POSSIBLE = "possible"
    UNLIKELY = "unlikely"
    EXCLUDED = "excluded"


# Latest onset, minutes after transfusion start, still compatible with
# the type: allergic/febrile/hypotensive 4h, TRALI 6h, TACO 12h, acute
# haemolytic and septic 24h, delayed haemolytic 28 days.
ONSET_WINDOW_MINUTES: dict[TransfusionReactionType, int] = {
    TransfusionReactionType.FEBRILE: 240, TransfusionReactionType.ALLERGIC: 240,
    TransfusionReactionType.ANAPHYLAXIS: 240, TransfusionReactionType.TRALI: 360,
    TransfusionReactionType.TACO: 720, TransfusionReactionType.HAEMOLYTIC_ACUTE: 1440,
    TransfusionReactionType.HAEMOLYTIC_DELAYED: 40320,
    TransfusionReactionType.HYPOTENSIVE: 240, TransfusionReactionType.SEPTIC: 1440,
}

# Evidence that alone proves the unit caused it, and evidence that
# strongly supports it, per type. Febrile/hypotensive have no proving
# test: they reach probable only by exclusion / vital pattern below.
_HAEMOLYTIC_DEFINITIVE = ("repeat_group_mismatch", "clerical_error")
_DEFINITIVE_EVIDENCE: dict[TransfusionReactionType, tuple[str, ...]] = {
    TransfusionReactionType.HAEMOLYTIC_ACUTE: _HAEMOLYTIC_DEFINITIVE,
    TransfusionReactionType.HAEMOLYTIC_DELAYED: _HAEMOLYTIC_DEFINITIVE,
    TransfusionReactionType.SEPTIC: ("culture_same_organism",),
}
_HAEMOLYTIC_STRONG = ("dat_positive", "antibody_identified", "haemolysis_markers")
_STRONG_EVIDENCE: dict[TransfusionReactionType, tuple[str, ...]] = {
    TransfusionReactionType.ALLERGIC: ("tryptase_elevated",),
    TransfusionReactionType.ANAPHYLAXIS: ("tryptase_elevated",),
    TransfusionReactionType.TRALI: ("donor_antibody_positive", "bilateral_infiltrates"),
    TransfusionReactionType.TACO: ("bnp_elevated", "diuretic_response"),
    TransfusionReactionType.HAEMOLYTIC_ACUTE: _HAEMOLYTIC_STRONG,
    TransfusionReactionType.HAEMOLYTIC_DELAYED: _HAEMOLYTIC_STRONG,
    TransfusionReactionType.SEPTIC: ("culture_unit_positive", "culture_patient_positive"),
}
_HAEMOLYTIC_NEGATIVE = ("dat_negative", "repeat_group_match")
_NEGATIVE_EVIDENCE: dict[TransfusionReactionType, tuple[str, ...]] = {
    TransfusionReactionType.FEBRILE: ("culture_negative", "dat_negative"),
    TransfusionReactionType.HAEMOLYTIC_ACUTE: _HAEMOLYTIC_NEGATIVE,
    TransfusionReactionType.HAEMOLYTIC_DELAYED: _HAEMOLYTIC_NEGATIVE,
    TransfusionReactionType.SEPTIC: ("culture_negative",),
    TransfusionReactionType.TACO: ("bnp_normal",),
}


@dataclass(frozen=True)
class ImputabilityAssessment:
    level: ImputabilityLevel
    reasons: tuple[str, ...]
    timing_compatible: bool
    window_minutes: int


def _cited(codes: tuple[str, ...], evidence: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(code for code in codes if code in evidence)


def assess_imputability(kind: TransfusionReactionType, *, onset_minutes: int,
                        evidence: tuple[str, ...], alternative: AlternativeCause,
                        delta: VitalDelta) -> ImputabilityAssessment:
    """Exact imputability: timing, proving/strong/negative evidence, rival cause."""
    cited = normalise_evidence(evidence)
    window = ONSET_WINDOW_MINUTES[kind]
    compatible = 0 <= onset_minutes <= window
    definitive = _cited(_DEFINITIVE_EVIDENCE.get(kind, ()), cited)
    strong = list(_cited(_STRONG_EVIDENCE.get(kind, ()), cited))
    negative = _cited(_NEGATIVE_EVIDENCE.get(kind, ()), cited)
    if kind is TransfusionReactionType.FEBRILE and "fever" in delta.flags \
            and {"culture_negative", "dat_negative"} <= set(cited):
        strong.append("exclusion_workup_negative")
    if kind is TransfusionReactionType.HYPOTENSIVE and "hypotension" in delta.flags:
        strong.append("hypotension_pattern")
    level: ImputabilityLevel
    reasons: tuple[str, ...]
    if onset_minutes < 0:
        level, reasons = ImputabilityLevel.EXCLUDED, ("onset_before_transfusion",)
    elif not compatible:
        level = ImputabilityLevel.EXCLUDED if negative or \
            alternative is AlternativeCause.DEFINITE else ImputabilityLevel.UNLIKELY
        reasons = ("outside_onset_window", *negative)
    elif alternative is AlternativeCause.DEFINITE:
        level = ImputabilityLevel.EXCLUDED if negative else ImputabilityLevel.UNLIKELY
        reasons = ("definite_alternative_cause", *negative)
    elif definitive and alternative is AlternativeCause.POSSIBLE:
        level = ImputabilityLevel.PROBABLE
        reasons = (*definitive, "possible_alternative_cause")
    elif definitive:
        level, reasons = ImputabilityLevel.DEFINITE, definitive
    elif strong and alternative is AlternativeCause.POSSIBLE:
        level = ImputabilityLevel.POSSIBLE
        reasons = (*strong, "possible_alternative_cause")
    elif strong:
        level, reasons = ImputabilityLevel.PROBABLE, tuple(strong)
    elif negative:
        level, reasons = ImputabilityLevel.UNLIKELY, negative
    else:
        level, reasons = ImputabilityLevel.POSSIBLE, ("timing_compatible_only",)
    return ImputabilityAssessment(level, reasons, compatible, window)


# Lab workup checklist per type. Every reaction gets the core four
# (clerical check, bag inspection, repeat group, DAT) because a
# clerical ABO error must be excluded whatever the presentation; the
# rest is the type-specific panel.
_CORE_WORKUP = ("clerical_check", "unit_inspection", "repeat_group", "dat")
_TYPE_WORKUP: dict[TransfusionReactionType, tuple[str, ...]] = {
    TransfusionReactionType.FEBRILE: ("blood_culture_patient", "blood_culture_unit"),
    TransfusionReactionType.ALLERGIC: ("tryptase",),
    TransfusionReactionType.ANAPHYLAXIS: ("tryptase", "ige_level"),
    TransfusionReactionType.TRALI: ("chest_imaging", "bnp", "fluid_balance_review",
                                    "donor_antibody_screen", "hla_hna_antibody"),
    TransfusionReactionType.TACO: ("chest_imaging", "bnp", "fluid_balance_review",
                                   "renal_function"),
    TransfusionReactionType.HAEMOLYTIC_ACUTE: ("antibody_screen", "repeat_crossmatch",
                                                "eluate", "ldh", "bilirubin",
                                                "haptoglobin", "renal_function",
                                                "coagulation_screen", "urine_haemoglobin"),
    TransfusionReactionType.HAEMOLYTIC_DELAYED: ("antibody_screen", "eluate", "ldh",
                                                  "bilirubin", "haptoglobin"),
    TransfusionReactionType.HYPOTENSIVE: ("renal_function",),
    TransfusionReactionType.SEPTIC: ("blood_culture_patient", "blood_culture_unit",
                                     "gram_stain_unit"),
}
WORKUP_TESTS = frozenset(_CORE_WORKUP).union(*_TYPE_WORKUP.values())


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
