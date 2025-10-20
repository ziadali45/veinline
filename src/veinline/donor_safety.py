"""Donor adverse-event surveillance: taxonomy, grading, exact rates.

Distinct from the bedside donor-reaction log (``reactions``) and from
recipient workups: this area is the haemovigilance return for harm to
the donor. Every event is classified by a closed taxonomy, graded for
severity and imputability from cited evidence by stated rules (never
typed in freehand), chased through recorded follow-up attempts, and
counted against recorded donations as exact rates per 10,000 — by
type, by collection site, and by first-time versus repeat donor — so
a rate is a ``Fraction`` an auditor can recompute, never a float.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.reactions import AlternativeCause, ImputabilityLevel
from veinline.validation import ParseableEnum


class DonorEventType(ParseableEnum):
    VASOVAGAL = "vasovagal"
    HAEMATOMA = "haematoma"
    NERVE_INJURY = "nerve_injury"
    ARTERIAL_PUNCTURE = "arterial_puncture"
    CITRATE_TOXICITY = "citrate_toxicity"
    ALLERGIC = "allergic"
    THROMBOPHLEBITIS = "thrombophlebitis"
    AIR_EMBOLISM = "air_embolism"
    OTHER = "other"


class DonorSeverityGrade(ParseableEnum):
    """ISBT-style donor grade 1-5; grade 3+ is the severe, exit-1 band."""

    GRADE_1 = "grade_1"  # mild: settled on site, no treatment beyond rest
    GRADE_2 = "grade_2"  # moderate: treatment, syncope, or prolonged recovery
    GRADE_3 = "grade_3"  # severe: hospitalisation or persistent deficit
    GRADE_4 = "grade_4"  # life-threatening intervention
    GRADE_5 = "grade_5"  # death

    @property
    def number(self) -> int:
        return int(self.value[-1])

    @property
    def is_severe(self) -> bool:
        return self in (DonorSeverityGrade.GRADE_3, DonorSeverityGrade.GRADE_4,
                        DonorSeverityGrade.GRADE_5)


class DonorExperience(ParseableEnum):
    FIRST_TIME = "first_time"
    REPEAT = "repeat"


@dataclass(frozen=True)
class EventDefinition:
    """One taxonomy row: where it strikes, when it can start, its chase.

    ``onset_window_minutes`` is the latest onset after needle insertion
    still compatible with the type; ``follow_up_days`` is when the
    first chase falls due for a non-severe event; ``alert_per_10000``
    is the exact rate above which a summary flags the type for review.
    Citrate toxicity only arises in apheresis, so its alert rate is
    read against apheresis donations in the guide, not all donations.
    """

    category: str  # local, systemic, or other
    onset_window_minutes: int
    follow_up_days: int
    alert_per_10000: Fraction


EVENT_DEFINITIONS: dict[DonorEventType, EventDefinition] = {
    DonorEventType.VASOVAGAL: EventDefinition("systemic", 1440, 2, Fraction(100)),
    DonorEventType.HAEMATOMA: EventDefinition("local", 10080, 7, Fraction(50)),
    DonorEventType.NERVE_INJURY: EventDefinition("local", 43200, 14, Fraction(1)),
    DonorEventType.ARTERIAL_PUNCTURE: EventDefinition("local", 1440, 3, Fraction(1, 2)),
    DonorEventType.CITRATE_TOXICITY: EventDefinition("systemic", 360, 1, Fraction(200)),
    DonorEventType.ALLERGIC: EventDefinition("systemic", 1440, 3, Fraction(10)),
    DonorEventType.THROMBOPHLEBITIS: EventDefinition("local", 20160, 7, Fraction(5)),
    DonorEventType.AIR_EMBOLISM: EventDefinition("systemic", 60, 1, Fraction(1, 10)),
    DonorEventType.OTHER: EventDefinition("other", 10080, 7, Fraction(50)),
}


def definition_for(event_type: DonorEventType) -> EventDefinition:
    return EVENT_DEFINITIONS[event_type]


# Evidence an event report may cite. Closed set: an unknown code is a
# recording error, never silently dropped from grading.
EVIDENCE_CODES = frozenset({
    "observed_on_site", "loss_of_consciousness", "fall_injury", "medical_treatment",
    "hospitalisation", "prolonged_recovery", "persistent_deficit",
    "life_threatening_intervention", "death", "imaging_confirmed",
    "nerve_conduction_abnormal", "pulsatile_flow_observed", "calcium_response",
    "symptoms_resolved_on_site", "alternative_diagnosis_confirmed",
})

# Evidence that alone proves the donation caused this type, and
# evidence that strongly supports it. Vasovagal and allergic events
# have no proving test: witnessed onset on site is their strong leg.
_DEFINITIVE_EVIDENCE: dict[DonorEventType, tuple[str, ...]] = {
    DonorEventType.NERVE_INJURY: ("nerve_conduction_abnormal",),
    DonorEventType.ARTERIAL_PUNCTURE: ("pulsatile_flow_observed", "imaging_confirmed"),
    DonorEventType.HAEMATOMA: ("imaging_confirmed",),
    DonorEventType.THROMBOPHLEBITIS: ("imaging_confirmed",),
    DonorEventType.AIR_EMBOLISM: ("imaging_confirmed",),
}
_STRONG_EVIDENCE: dict[DonorEventType, tuple[str, ...]] = {
    DonorEventType.VASOVAGAL: ("observed_on_site", "loss_of_consciousness"),
    DonorEventType.ALLERGIC: ("observed_on_site",),
    DonorEventType.CITRATE_TOXICITY: ("calcium_response", "observed_on_site"),
    DonorEventType.NERVE_INJURY: ("observed_on_site", "persistent_deficit"),
    DonorEventType.ARTERIAL_PUNCTURE: ("observed_on_site",),
    DonorEventType.HAEMATOMA: ("observed_on_site",),
}


def normalise_codes(codes: tuple[str, ...], allowed: frozenset[str],
                    noun: str) -> tuple[str, ...]:
    """Validate and de-duplicate codes against a closed set, in order."""
    seen: list[str] = []
    for code in codes:
        cleaned = code.strip().lower().replace("-", "_")
        if cleaned not in allowed:
            reject(f"unknown {noun} {code!r}", f"unknown_{noun.replace(' ', '_')}")
        if cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


def normalise_evidence(codes: tuple[str, ...]) -> tuple[str, ...]:
    return normalise_codes(codes, EVIDENCE_CODES, "evidence")


# Risk factors, each scoped to the types it can plausibly drive: a
# citrate-rate factor on a haematoma is a recording error, refused
# rather than stored as noise in the risk-factor return.
_LOCAL = frozenset(t for t, d in EVENT_DEFINITIONS.items() if d.category == "local")
_VASOVAGAL = frozenset({DonorEventType.VASOVAGAL})
_CITRATE = frozenset({DonorEventType.CITRATE_TOXICITY})
RISK_FACTOR_TYPES: dict[str, frozenset[DonorEventType]] = {
    "first_time_donation": frozenset(DonorEventType),
    "young_donor": _VASOVAGAL, "low_weight": _VASOVAGAL,
    "low_blood_volume": _VASOVAGAL, "prior_vasovagal": _VASOVAGAL,
    "anxiety": _VASOVAGAL, "fasting": _VASOVAGAL,
    "sleep_deprivation": _VASOVAGAL,
    "high_volume_collection": _VASOVAGAL | _CITRATE,
    "needle_repositioning": _LOCAL, "difficult_venepuncture": _LOCAL,
    "small_veins": _LOCAL,
    "anticoagulant_use": frozenset({DonorEventType.HAEMATOMA,
                                    DonorEventType.ARTERIAL_PUNCTURE}),
    "high_citrate_rate": _CITRATE, "low_calcium": _CITRATE,
    "long_apheresis": _CITRATE,
}
RISK_FACTORS = frozenset(RISK_FACTOR_TYPES)


def normalise_risk_factors(codes: tuple[str, ...],
                           event_type: DonorEventType) -> tuple[str, ...]:
    factors = normalise_codes(codes, RISK_FACTORS, "risk factor")
    for factor in factors:
        if event_type not in RISK_FACTOR_TYPES[factor]:
            reject(f"risk factor {factor} does not apply to {event_type.value}",
                   "risk_factor_not_applicable")
    return factors


@dataclass(frozen=True)
class DonorEventAssessment:
    severity: DonorSeverityGrade
    severity_reasons: tuple[str, ...]
    imputability: ImputabilityLevel
    imputability_reasons: tuple[str, ...]
    timing_compatible: bool


_GRADE_3_EVIDENCE = ("hospitalisation", "persistent_deficit")
_GRADE_2_EVIDENCE = ("medical_treatment", "prolonged_recovery",
                     "loss_of_consciousness", "fall_injury")


def _grade(evidence: tuple[str, ...]) -> tuple[DonorSeverityGrade, tuple[str, ...]]:
    if "death" in evidence:
        return DonorSeverityGrade.GRADE_5, ("death",)
    if "life_threatening_intervention" in evidence:
        return DonorSeverityGrade.GRADE_4, ("life_threatening_intervention",)
    severe = tuple(code for code in _GRADE_3_EVIDENCE if code in evidence)
    if severe:
        return DonorSeverityGrade.GRADE_3, severe
    moderate = tuple(code for code in _GRADE_2_EVIDENCE if code in evidence)
    if moderate:
        return DonorSeverityGrade.GRADE_2, moderate
    return DonorSeverityGrade.GRADE_1, ("symptoms_only",)


def assess_event(event_type: DonorEventType, *, onset_minutes: int,
                 evidence: tuple[str, ...],
                 alternative: AlternativeCause) -> DonorEventAssessment:
    """Exact severity and imputability from evidence, onset, rival cause.

    Severity is the worst outcome cited. Imputability follows the
    recipient-workup shape: proving evidence inside the type's onset
    window is definite (probable with a possible rival cause), strong
    evidence is probable, a confirmed alternative diagnosis or onset
    outside the window excludes or downgrades, and timing alone is
    possible. A negative onset is refused by validation, not graded.
    """
    cited = normalise_evidence(evidence)
    severity, severity_reasons = _grade(cited)
    window = definition_for(event_type).onset_window_minutes
    compatible = 0 <= onset_minutes <= window
    definitive = tuple(c for c in _DEFINITIVE_EVIDENCE.get(event_type, ()) if c in cited)
    strong = tuple(c for c in _STRONG_EVIDENCE.get(event_type, ()) if c in cited)
    confirmed_alternative = "alternative_diagnosis_confirmed" in cited
    level: ImputabilityLevel
    reasons: tuple[str, ...]
    if not compatible:
        level = ImputabilityLevel.EXCLUDED if confirmed_alternative \
            or alternative is AlternativeCause.DEFINITE else ImputabilityLevel.UNLIKELY
        reasons = ("outside_onset_window",)
    elif confirmed_alternative or alternative is AlternativeCause.DEFINITE:
        level = ImputabilityLevel.EXCLUDED if confirmed_alternative \
            else ImputabilityLevel.UNLIKELY
        reasons = ("alternative_diagnosis_confirmed",) if confirmed_alternative \
            else ("definite_alternative_cause",)
    elif definitive and alternative is AlternativeCause.POSSIBLE:
        level, reasons = ImputabilityLevel.PROBABLE, (*definitive, "possible_alternative_cause")
    elif definitive:
        level, reasons = ImputabilityLevel.DEFINITE, definitive
    elif strong and alternative is AlternativeCause.POSSIBLE:
        level, reasons = ImputabilityLevel.POSSIBLE, (*strong, "possible_alternative_cause")
    elif strong:
        level, reasons = ImputabilityLevel.PROBABLE, strong
    else:
        level, reasons = ImputabilityLevel.POSSIBLE, ("timing_compatible_only",)
    return DonorEventAssessment(severity, severity_reasons, level, reasons, compatible)
