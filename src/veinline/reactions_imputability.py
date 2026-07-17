"""Transfusion reaction imputability and workup checklist.

Split from veinline.reactions, which keeps workup assessment,
TRALI/TACO discrimination, and reaction records and re-exports
these names."""
from __future__ import annotations

from dataclasses import dataclass

from veinline.reactions_grading import (
    TransfusionReactionType,
    VitalDelta,
    normalise_evidence,
)
from veinline.validation import (
    ParseableEnum,
)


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


