"""Adverse donor reactions and their follow-up rules."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from fractions import Fraction

from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    parse_enum,
    require_identifier,
    require_optional_identifier,
    require_text,
)


class ReactionType(ParseableEnum):
    VASOVAGAL = "vasovagal"
    HAEMATOMA = "haematoma"
    CITRATE_REACTION = "citrate_reaction"
    NERVE_INJURY = "nerve_injury"
    ALLERGIC = "allergic"
    OTHER = "other"


# Not a ParseableEnum: its established parse field is "severity",
# not the class-derived "reaction_severity".
class ReactionSeverity(Enum):
    MILD = "mild"
    MODERATE = "moderate"
    SEVERE = "severe"

    @classmethod
    def parse(cls, text: str) -> ReactionSeverity:
        return parse_enum(cls, text, field="severity")


# Days after the reaction by which follow-up contact is due; severe
# reactions are chased first.
FOLLOW_UP_DUE_AFTER_DAYS: dict[ReactionSeverity, int] = {
    ReactionSeverity.SEVERE: 1, ReactionSeverity.MODERATE: 3, ReactionSeverity.MILD: 7,
}


@dataclass(frozen=True)
class DonorReaction:
    reaction_id: str
    donor_id: str
    reaction_type: ReactionType
    severity: ReactionSeverity
    occurred_at: datetime
    symptoms: str
    donation_id: str | None = None
    treatment: str = ""
    resolved_at: datetime | None = None
    follow_up_required: bool = False
    follow_up_notes: str = ""

    @property
    def is_resolved(self) -> bool:
        return self.resolved_at is not None

    @property
    def needs_follow_up(self) -> bool:
        """Open follow-up: flagged for it, or severe, and unresolved."""
        severe = self.severity is ReactionSeverity.SEVERE
        return not self.is_resolved and (self.follow_up_required or severe)

    def follow_up_due_at(self) -> datetime:
        return self.occurred_at + timedelta(days=FOLLOW_UP_DUE_AFTER_DAYS[self.severity])

    def is_follow_up_due(self, now: datetime) -> bool:
        return self.needs_follow_up and now >= self.follow_up_due_at()


def validate_reaction(reaction: DonorReaction, *, now: datetime) -> DonorReaction:
    """Return a normalised reaction, refusing inconsistent records."""
    require_identifier(reaction.reaction_id, "reaction_id")
    require_identifier(reaction.donor_id, "donor_id")
    require_optional_identifier(reaction.donation_id, "donation_id")
    require_text(reaction.symptoms, "symptoms")
    require_aware(reaction.occurred_at, message="occurred_at must carry a timezone")
    if reaction.occurred_at > now:
        message = f"occurred_at {reaction.occurred_at.isoformat()} is in the future"
        reject(message, "future_occurred_at")
    if reaction.resolved_at is not None and reaction.resolved_at < reaction.occurred_at:
        reject("resolved_at cannot be before occurred_at", "resolved_before_occurred")
    # A severe reaction without planned follow-up would fall out of
    # every chase list, so the flag is mandatory at that severity.
    if reaction.severity is ReactionSeverity.SEVERE and not reaction.follow_up_required:
        reject("a severe reaction requires follow-up", "severe_reaction_needs_follow_up")
    donation_id = reaction.donation_id.strip() if reaction.donation_id else None
    return replace(reaction, reaction_id=reaction.reaction_id.strip(),
                   donor_id=reaction.donor_id.strip(), symptoms=reaction.symptoms.strip(),
                   treatment=reaction.treatment.strip(), donation_id=donation_id,
                   follow_up_notes=reaction.follow_up_notes.strip())


# --- Transfusion reaction workup -------------------------------------------
# Distinct from donor reactions above: a recipient reacts to a unit, and
# the workup grades severity, assesses imputability, checks the lab
# checklist for the type, and sets reporting deadlines. All thresholds
# are exact integers (temperature in tenths of a degree) so a grade
# never turns on float rounding.


class TransfusionReactionType(ParseableEnum):
    FEBRILE = "febrile"
    ALLERGIC = "allergic"
    ANAPHYLAXIS = "anaphylaxis"
    TRALI = "trali"
    TACO = "taco"
    HAEMOLYTIC_ACUTE = "haemolytic_acute"
    HAEMOLYTIC_DELAYED = "haemolytic_delayed"
    HYPOTENSIVE = "hypotensive"
    SEPTIC = "septic"


class SeverityGrade(ParseableEnum):
    """Workup grade 1-4; grade 3+ is the severe, exit-1 band."""

    GRADE_1 = "grade_1"  # mild: symptoms only
    GRADE_2 = "grade_2"  # moderate: treatment / prolonged stay
    GRADE_3 = "grade_3"  # severe: life-threatening intervention
    GRADE_4 = "grade_4"  # fatal

    @property
    def number(self) -> int:
        return int(self.value[-1])

    @property
    def is_severe(self) -> bool:
        return self in (SeverityGrade.GRADE_3, SeverityGrade.GRADE_4)


# Evidence codes a workup may cite. A closed set: an unknown code is a
# recording error, never silently dropped from the assessment.
EVIDENCE_CODES = frozenset({
    "transfusion_stopped", "treatment_given", "hospitalisation_prolonged",
    "airway_compromise", "intubation", "vasopressor", "icu_admission",
    "organ_failure", "death", "dyspnoea", "bilateral_infiltrates",
    "fluid_overload", "raised_jvp", "cardiomegaly", "dat_positive",
    "dat_negative", "repeat_group_mismatch", "repeat_group_match",
    "clerical_error", "antibody_identified", "haemolysis_markers",
    "culture_patient_positive", "culture_unit_positive",
    "culture_same_organism", "culture_negative", "donor_antibody_positive",
    "bnp_elevated", "bnp_normal", "diuretic_response", "tryptase_elevated",
})


def normalise_evidence(codes: tuple[str, ...]) -> tuple[str, ...]:
    """Validate and de-duplicate evidence codes, preserving order."""
    seen: list[str] = []
    for code in codes:
        cleaned = code.strip().lower().replace("-", "_")
        if cleaned not in EVIDENCE_CODES:
            reject(f"unknown evidence code {code!r}", "unknown_evidence")
        if cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


@dataclass(frozen=True)
class VitalSigns:
    """One observation set; temperature in exact tenths of a degree."""

    temp_tenths: int
    systolic: int
    diastolic: int
    pulse: int
    resp_rate: int
    spo2: int

    def __post_init__(self) -> None:
        ranges = (("temp_tenths", self.temp_tenths, 300, 430),
                  ("systolic", self.systolic, 40, 300),
                  ("diastolic", self.diastolic, 20, 200),
                  ("pulse", self.pulse, 20, 250),
                  ("resp_rate", self.resp_rate, 4, 80),
                  ("spo2", self.spo2, 50, 100))
        for field, value, low, high in ranges:
            if not low <= value <= high:
                reject(f"{field} {value} outside {low}..{high}", f"{field}_out_of_range")
        if self.diastolic >= self.systolic:
            reject("diastolic must be below systolic", "diastolic_not_below_systolic")


# Exact vital-flag thresholds: fever 38.0C with a 1.0C rise, systolic
# swing 30, pulse rise 20, resp rise 8, SpO2 fall 3 (see analyse_vitals).
VITAL_THRESHOLDS = {"fever_temp": 380, "fever_rise": 10, "high_fever_temp": 390,
                    "systolic_swing": 30, "low_systolic": 90, "pulse_rise": 20,
                    "high_pulse": 100, "resp_rise": 8, "high_resp": 24,
                    "spo2_fall": 3, "low_spo2": 90, "severe_spo2": 85}


@dataclass(frozen=True)
class VitalDelta:
    """Post-minus-pre deltas with the exact flags they trigger."""

    temp_tenths: int
    systolic: int
    diastolic: int
    pulse: int
    resp_rate: int
    spo2: int
    flags: tuple[str, ...]


def analyse_vitals(pre: VitalSigns, post: VitalSigns) -> VitalDelta:
    """Delta analysis: each flag has one stated exact threshold."""
    delta = VitalDelta(post.temp_tenths - pre.temp_tenths, post.systolic - pre.systolic,
                       post.diastolic - pre.diastolic, post.pulse - pre.pulse,
                       post.resp_rate - pre.resp_rate, post.spo2 - pre.spo2, ())
    t = VITAL_THRESHOLDS
    checks = (
        ("fever", post.temp_tenths >= t["fever_temp"] and delta.temp_tenths >= t["fever_rise"]),
        ("high_fever", post.temp_tenths >= t["high_fever_temp"]),
        ("hypotension", delta.systolic <= -t["systolic_swing"]
         or post.systolic < t["low_systolic"]),
        ("hypertension", delta.systolic >= t["systolic_swing"]),
        ("tachycardia", delta.pulse >= t["pulse_rise"] or post.pulse > t["high_pulse"]),
        ("tachypnoea", delta.resp_rate >= t["resp_rise"] or post.resp_rate > t["high_resp"]),
        ("hypoxia", delta.spo2 <= -t["spo2_fall"] or post.spo2 < t["low_spo2"]),
        ("severe_hypoxia", post.spo2 < t["severe_spo2"]),
    )
    flags = tuple(name for name, hit in checks if hit)
    return replace(delta, flags=flags)


@dataclass(frozen=True)
class GradeAssessment:
    grade: SeverityGrade
    reasons: tuple[str, ...]


# Grade 3 triggers: life-threatening physiology or the interventions
# that answer it. Grade 2: the transfusion was stopped and treated, the
# stay lengthened, or vitals crossed a moderate flag. Anything else
# with symptoms recorded is grade 1; death is grade 4 by definition.
_GRADE_3_EVIDENCE = ("airway_compromise", "intubation", "vasopressor",
                     "icu_admission", "organ_failure")
_GRADE_2_EVIDENCE = ("hospitalisation_prolonged", "dyspnoea")
_GRADE_2_FLAGS = ("high_fever", "hypotension", "hypoxia")


def grade_reaction(evidence: tuple[str, ...], delta: VitalDelta) -> GradeAssessment:
    """Grade severity from evidence and vital flags, reasons stated."""
    cited = normalise_evidence(evidence)
    if "death" in cited:
        return GradeAssessment(SeverityGrade.GRADE_4, ("death",))
    severe = [code for code in _GRADE_3_EVIDENCE if code in cited]
    if "severe_hypoxia" in delta.flags:
        severe.append("severe_hypoxia")
    if severe:
        return GradeAssessment(SeverityGrade.GRADE_3, tuple(severe))
    moderate = [code for code in _GRADE_2_EVIDENCE if code in cited]
    if "transfusion_stopped" in cited and "treatment_given" in cited:
        moderate.append("stopped_and_treated")
    moderate.extend(flag for flag in _GRADE_2_FLAGS if flag in delta.flags)
    if moderate:
        return GradeAssessment(SeverityGrade.GRADE_2, tuple(moderate))
    return GradeAssessment(SeverityGrade.GRADE_1, ("symptoms_only",))


# Reporting deadlines in hours from onset: (notify, full report). A
# fatal reaction is notified within the hour; a mild one still enters
# the haemovigilance return inside a month. Policy stated once here.
REPORTING_DEADLINE_HOURS: dict[SeverityGrade, tuple[int, int]] = {
    SeverityGrade.GRADE_1: (168, 720),
    SeverityGrade.GRADE_2: (72, 336),
    SeverityGrade.GRADE_3: (24, 168),
    SeverityGrade.GRADE_4: (1, 24),
}


@dataclass(frozen=True)
class ReportingDeadlines:
    notify_by: datetime
    report_by: datetime

    def notify_overdue(self, now: datetime) -> bool:
        return now > self.notify_by

    def report_overdue(self, now: datetime) -> bool:
        return now > self.report_by


def reporting_deadlines(grade: SeverityGrade, onset_at: datetime) -> ReportingDeadlines:
    require_aware(onset_at, message="onset_at must carry a timezone")
    notify_hours, report_hours = REPORTING_DEADLINE_HOURS[grade]
    return ReportingDeadlines(onset_at + timedelta(hours=notify_hours),
                              onset_at + timedelta(hours=report_hours))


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
_DEFINITIVE_EVIDENCE: dict[TransfusionReactionType, tuple[str, ...]] = {
    TransfusionReactionType.HAEMOLYTIC_ACUTE: ("repeat_group_mismatch", "clerical_error"),
    TransfusionReactionType.HAEMOLYTIC_DELAYED: ("repeat_group_mismatch", "clerical_error"),
    TransfusionReactionType.SEPTIC: ("culture_same_organism",),
}
_STRONG_EVIDENCE: dict[TransfusionReactionType, tuple[str, ...]] = {
    TransfusionReactionType.ALLERGIC: ("tryptase_elevated",),
    TransfusionReactionType.ANAPHYLAXIS: ("tryptase_elevated",),
    TransfusionReactionType.TRALI: ("donor_antibody_positive", "bilateral_infiltrates"),
    TransfusionReactionType.TACO: ("bnp_elevated", "diuretic_response"),
    TransfusionReactionType.HAEMOLYTIC_ACUTE: ("dat_positive", "antibody_identified",
                                                "haemolysis_markers"),
    TransfusionReactionType.HAEMOLYTIC_DELAYED: ("dat_positive", "antibody_identified",
                                                  "haemolysis_markers"),
    TransfusionReactionType.SEPTIC: ("culture_unit_positive", "culture_patient_positive"),
}
_NEGATIVE_EVIDENCE: dict[TransfusionReactionType, tuple[str, ...]] = {
    TransfusionReactionType.FEBRILE: ("culture_negative", "dat_negative"),
    TransfusionReactionType.HAEMOLYTIC_ACUTE: ("dat_negative", "repeat_group_match"),
    TransfusionReactionType.HAEMOLYTIC_DELAYED: ("dat_negative", "repeat_group_match"),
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
    seen: list[str] = []
    for code in codes:
        cleaned = code.strip().lower().replace("-", "_")
        if cleaned not in WORKUP_TESTS:
            reject(f"unknown workup test {code!r}", "unknown_workup_test")
        if cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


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
    cited = normalise_evidence(evidence)
    trali = [("bilateral_infiltrates", 2), ("donor_antibody_positive", 2),
             ("bnp_normal", 1)]
    taco = [("fluid_overload", 2), ("bnp_elevated", 2), ("diuretic_response", 2),
            ("raised_jvp", 1), ("cardiomegaly", 1)]
    trali_hits = [(code, pts) for code, pts in trali if code in cited]
    taco_hits = [(code, pts) for code, pts in taco if code in cited]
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
