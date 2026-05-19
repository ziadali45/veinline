"""Transfusion reaction grading: types, evidence, vitals, deadlines.

The leaf half of the recipient workup: what kind of reaction it is,
the closed evidence-code set a workup may cite, exact vital-sign
deltas, the severity grade they support, and haemovigilance reporting
deadlines. Imputability, the lab checklist, and the reaction record
live in ``veinline.reactions``, which re-exports the public names
here so existing callers keep working. All thresholds are exact
integers (temperature in tenths of a degree) so a grade never turns
on float rounding.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, normalise_codes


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
    return normalise_codes(codes, EVIDENCE_CODES, "evidence")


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


def _present(codes: tuple[str, ...], cited: tuple[str, ...]) -> list[str]:
    return [code for code in codes if code in cited]


def grade_reaction(evidence: tuple[str, ...], delta: VitalDelta) -> GradeAssessment:
    """Grade severity from evidence and vital flags, reasons stated."""
    cited_evidence = normalise_evidence(evidence)
    if "death" in cited_evidence:
        return GradeAssessment(SeverityGrade.GRADE_4, ("death",))
    severe = _present(_GRADE_3_EVIDENCE, cited_evidence)
    if "severe_hypoxia" in delta.flags:
        severe.append("severe_hypoxia")
    if severe:
        return GradeAssessment(SeverityGrade.GRADE_3, tuple(severe))
    moderate = _present(_GRADE_2_EVIDENCE, cited_evidence)
    if "transfusion_stopped" in cited_evidence and "treatment_given" in cited_evidence:
        moderate.append("stopped_and_treated")
    moderate.extend(_present(_GRADE_2_FLAGS, delta.flags))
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

