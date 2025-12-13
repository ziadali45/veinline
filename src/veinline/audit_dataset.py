"""National transfusion audit dataset: site submissions, benchmarked.

Sites submit one aggregate return per indicator and period: eligible
cases, exclusions, and the numerator/denominator the case definition
names, plus per-field completeness counts over the eligible cases.
Completeness is a weighted exact fraction (identity and indication
weigh more than a timestamp), validation separates impossible counts
(refused) from incomplete returns (stored, flagged, exit 1), and
benchmarking compares a site with same-period peers by exact rates,
percentiles and quartiles, with funnel-plot control limits from the
documented normal approximation to the binomial. Nothing is clamped
or silently dropped: excluded peers are counted, not hidden.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from veinline import validation
from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import require_aware

MAX_CASES = 1_000_000
MAX_PERIOD_DAYS = 366
LATE_SUBMISSION_DAYS = 90
COMPLETENESS_THRESHOLD = Fraction(19, 20)
MAX_EXCLUDED_SHARE = Fraction(1, 5)


class AuditIndicator(validation.ParseableEnum):
    APPROPRIATE_RED_CELL = "appropriate_red_cell"
    SINGLE_UNIT_RED_CELL = "single_unit_red_cell"
    CONSENT_DOCUMENTED = "consent_documented"
    TRACEABILITY_COMPLETE = "traceability_complete"
    PREOP_ANAEMIA_SCREENED = "preop_anaemia_screened"
    APPROPRIATE_PLATELET = "appropriate_platelet"
    COMPONENT_WASTAGE = "component_wastage"


@dataclass(frozen=True)
class CaseDefinition:
    """What one indicator counts, and which direction is better."""

    indicator: AuditIndicator
    title: str
    numerator_definition: str
    denominator_definition: str
    higher_is_better: bool
    minimum_denominator: int


def _definition(indicator: AuditIndicator, title: str, numerator: str,
                denominator: str, *, higher: bool, minimum: int) -> CaseDefinition:
    return CaseDefinition(indicator, title, numerator, denominator, higher, minimum)


CASE_DEFINITIONS: dict[AuditIndicator, CaseDefinition] = {
    item.indicator: item for item in (
        _definition(AuditIndicator.APPROPRIATE_RED_CELL, "Appropriate red-cell transfusion",
                    "red-cell episodes meeting the guideline indication and threshold",
                    "all red-cell transfusion episodes in the period", higher=True, minimum=30),
        _definition(AuditIndicator.SINGLE_UNIT_RED_CELL, "Single-unit red-cell policy",
                    "red-cell episodes of one unit followed by reassessment",
                    "all red-cell transfusion episodes in the period", higher=True, minimum=30),
        _definition(AuditIndicator.CONSENT_DOCUMENTED, "Consent documented",
                    "transfused patients with consent or best-interests record",
                    "all transfused patients in the period", higher=True, minimum=30),
        _definition(AuditIndicator.TRACEABILITY_COMPLETE, "Traceability complete",
                    "issued units with a recorded final fate",
                    "all units issued in the period", higher=True, minimum=50),
        _definition(AuditIndicator.PREOP_ANAEMIA_SCREENED, "Pre-operative anaemia screened",
                    "elective patients screened for anaemia before surgery",
                    "elective patients in procedures with expected blood loss",
                    higher=True, minimum=30),
        _definition(AuditIndicator.APPROPRIATE_PLATELET, "Appropriate platelet transfusion",
                    "platelet episodes meeting the guideline indication and count",
                    "all platelet transfusion episodes in the period", higher=True, minimum=20),
        _definition(AuditIndicator.COMPONENT_WASTAGE, "Component wastage",
                    "units wasted after issue or expiry at the site",
                    "all units issued to the site in the period", higher=False, minimum=50),
    )}


@dataclass(frozen=True)
class DatasetField:
    """One required dataset field and its completeness weight."""

    field_name: str
    weight: int


# Identity, indication and outcome carry the audit; a missing
# timestamp weakens a case without voiding it, hence the weights.
REQUIRED_FIELDS: tuple[DatasetField, ...] = (
    DatasetField("case_ref", 3), DatasetField("indication", 3),
    DatasetField("component_type", 2), DatasetField("units_transfused", 2),
    DatasetField("pre_transfusion_hb", 2), DatasetField("consent_recorded", 2),
    DatasetField("outcome_recorded", 2), DatasetField("transfused_at", 1),
)
FIELD_WEIGHTS = {item.field_name: item.weight for item in REQUIRED_FIELDS}


@dataclass(frozen=True)
class AuditDatasetSubmission(Noted):
    """One site's aggregate return for one indicator and period."""

    submission_id: str
    site_code: str
    period_start: date
    period_end: date
    indicator: AuditIndicator
    eligible_cases: int
    excluded_cases: int
    denominator: int
    numerator: int
    submitted_at: datetime
    actor: str

    @property
    def definition(self) -> CaseDefinition:
        return CASE_DEFINITIONS[self.indicator]

    @property
    def rate(self) -> Fraction | None:
        return None if not self.denominator else Fraction(self.numerator, self.denominator)


@dataclass(frozen=True)
class FieldCompleteness:
    """How many eligible cases carried one required field."""

    submission_id: str
    field_name: str
    present_count: int
    expected_count: int

    @property
    def fraction(self) -> Fraction | None:
        if not self.expected_count:
            return None
        return Fraction(self.present_count, self.expected_count)


def completeness_score(fields: tuple[FieldCompleteness, ...]) -> Fraction | None:
    """Weighted present over weighted expected, exact; None if no cases."""
    weighted_present = sum(FIELD_WEIGHTS[item.field_name] * item.present_count
                           for item in fields)
    weighted_expected = sum(FIELD_WEIGHTS[item.field_name] * item.expected_count
                            for item in fields)
    return None if not weighted_expected else Fraction(weighted_present, weighted_expected)


def validate_submission(
        submission: AuditDatasetSubmission,
        fields: tuple[FieldCompleteness, ...],
) -> tuple[AuditDatasetSubmission, tuple[FieldCompleteness, ...]]:
    """Normalise a return, refusing impossible cross-field counts.

    Incomplete-but-possible returns pass here and are flagged by
    ``validation_report``; counts that cannot all be true at once
    (numerator above denominator, exclusions not reconciling with
    eligibility, a field expected on other than every eligible case)
    are unusable input and refused outright.
    """
    require_aware(submission.submitted_at, message="submitted_at must carry a timezone")
    if submission.period_end < submission.period_start:
        reject("period_end must not be before period_start", "audit_dataset_period_inverted")
    if (submission.period_end - submission.period_start).days + 1 > MAX_PERIOD_DAYS:
        reject(f"an audit period spans at most {MAX_PERIOD_DAYS} days",
               "audit_dataset_period_too_long")
    if submission.submitted_at.date() < submission.period_end:
        reject("a return cannot be submitted before its period ends",
               "audit_dataset_submitted_early")
    for name in ("eligible_cases", "excluded_cases", "denominator", "numerator"):
        validation.require_int_range(getattr(submission, name), name,
                                     minimum=0, maximum=MAX_CASES)
    if submission.numerator > submission.denominator:
        reject("numerator must not exceed denominator", "audit_dataset_numerator_above_denominator")
    if submission.denominator + submission.excluded_cases != submission.eligible_cases:
        reject("denominator plus excluded_cases must equal eligible_cases",
               "audit_dataset_cases_unreconciled")
    checked = validation.cleaned_record(
        submission, submission_id=validation.require_identifier,
        site_code=validation.require_identifier,
        actor=(validation.require_text, "actor"))
    names = [item.field_name.strip() for item in fields]
    if sorted(names) != sorted(FIELD_WEIGHTS):
        reject("completeness must report each required field exactly once: "
               + ", ".join(FIELD_WEIGHTS), "audit_dataset_fields_incomplete")
    checked_fields = []
    for item in fields:
        validation.require_int_range(item.present_count, "present_count",
                                     minimum=0, maximum=MAX_CASES)
        if item.expected_count != checked.eligible_cases:
            reject(f"field {item.field_name.strip()} is expected on every eligible case "
                   f"({checked.eligible_cases}), not {item.expected_count}",
                   "audit_dataset_expected_mismatch")
        if item.present_count > item.expected_count:
            reject(f"field {item.field_name.strip()} present above its expected count",
                   "audit_dataset_present_above_expected")
        checked_fields.append(FieldCompleteness(
            checked.submission_id, item.field_name.strip(),
            item.present_count, item.expected_count))
    order = {name: index for index, name in enumerate(FIELD_WEIGHTS)}
    checked_fields.sort(key=lambda item: order[item.field_name])
    return checked, tuple(checked_fields)


@dataclass(frozen=True)
class ValidationReport:
    """Completeness verdict on one return; issues are stable codes."""

    submission_id: str
    completeness: Fraction | None
    missing_fields: tuple[str, ...]
    issues: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return not self.issues


def validation_report(submission: AuditDatasetSubmission,
                      fields: tuple[FieldCompleteness, ...]) -> ValidationReport:
    """Flag an incomplete return without refusing to store it."""
    score = completeness_score(fields)
    missing = tuple(item.field_name for item in fields
                    if item.present_count < item.expected_count)
    issues: list[str] = []
    if score is None:
        issues.append("no_eligible_cases")
    elif score < COMPLETENESS_THRESHOLD:
        issues.append("completeness_below_threshold")
    if not submission.denominator:
        issues.append("denominator_zero")
    elif submission.denominator < submission.definition.minimum_denominator:
        issues.append("denominator_below_minimum")
    if submission.eligible_cases and Fraction(
            submission.excluded_cases, submission.eligible_cases) > MAX_EXCLUDED_SHARE:
        issues.append("excluded_share_high")
    if (submission.submitted_at.date() - submission.period_end).days > LATE_SUBMISSION_DAYS:
        issues.append("submitted_late")
    return ValidationReport(submission.submission_id, score, missing, tuple(issues))
