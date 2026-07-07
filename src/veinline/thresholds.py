"""Transfusion threshold appropriateness assessment.

Contexts, policies, and decision validation live in
veinline.thresholds_policy and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.failures import reject
from veinline.records import Reasoned
from veinline.thresholds_policy import (
    MAX_UNITS,
    MEASUREMENT_FIELDS,
    MIN_OVERRIDE_JUSTIFICATION_CHARS,
    POLICIES,
    OverrideReason,
    ThresholdContext,
    ThresholdDecision,
    ThresholdPolicy,
    Trigger,
    validate_decision,
)
from veinline.validation import (
    ParseableEnum,
)

__all__ = [
    "FIBRINOGEN_RISE_PER_POOL",
    "HB_RISE_PER_UNIT_G_L",
    "MAX_UNITS",
    "MEASUREMENT_FIELDS",
    "MIN_OVERRIDE_JUSTIFICATION_CHARS",
    "PLASMA_DOSE_ML_PER_KG",
    "PLASMA_UNIT_ML",
    "PLATELET_RISE_PER_DOSE",
    "POLICIES",
    "REASSESSMENT",
    "Appropriateness",
    "IndicationStanding",
    "OverrideReason",
    "ThresholdAssessment",
    "ThresholdContext",
    "ThresholdDecision",
    "ThresholdPolicy",
    "Trigger",
    "assess_decision",
    "standing_for",
    "validate_decision",
]

PLASMA_DOSE_ML_PER_KG = 15
PLASMA_UNIT_ML = 250
# Expected rise from one unit/dose/pool, the exact divisor behind
# every estimated-units-to-target figure below.
HB_RISE_PER_UNIT_G_L = 10
PLATELET_RISE_PER_DOSE = 30
FIBRINOGEN_RISE_PER_POOL = Fraction(1, 2)

class IndicationStanding(ParseableEnum):
    INDICATED = "indicated"
    BORDERLINE = "borderline"  # at the line / in the consider band
    NOT_INDICATED = "not_indicated"


class Appropriateness(ParseableEnum):
    APPROPRIATE = "appropriate"
    APPROPRIATE_WITH_OVERRIDE = "appropriate_with_override"
    BORDERLINE = "borderline"
    INAPPROPRIATE = "inappropriate"


# Reassessment window after a decision, exact minutes: earliest the
# repeat measurement means anything, latest it may wait, and what is
# rechecked. A further unit before that window is the single-unit
# breach the classification below names.
REASSESSMENT = {
    ComponentType.RED_CELLS: (15, 240, "haemoglobin and symptoms"),
    ComponentType.PLATELETS: (10, 60, "platelet count and increment"),
    ComponentType.PLASMA: (30, 60, "INR and APTT"),
    ComponentType.CRYOPRECIPITATE: (30, 60, "fibrinogen"),
}
# Bleeding/physiology contexts where waiting to reassess between
# units would itself be unsafe; plasma is weight-dosed, not single.
_SINGLE_UNIT_EXEMPT = frozenset({
    ThresholdContext.ACTIVE_BLEEDING, ThresholdContext.HAEMODYNAMIC_INSTABILITY,
    ThresholdContext.PLATELET_ACTIVE_BLEEDING, ThresholdContext.INTRACRANIAL_BLEEDING,
    ThresholdContext.MASSIVE_TRANSFUSION, ThresholdContext.OBSTETRIC_BLEEDING,
    ThresholdContext.TRAUMA_BLEEDING})
_WITHHOLDING_OVERRIDES = frozenset({OverrideReason.PATIENT_REFUSAL,
                                    OverrideReason.PALLIATIVE_CARE,
                                    OverrideReason.CLINICIAN_JUDGEMENT})
_CLINICIAN = frozenset({OverrideReason.CLINICIAN_JUDGEMENT})
_GIVING_OVERRIDES = {
    ComponentType.RED_CELLS: _CLINICIAN | {
        OverrideReason.SYMPTOMATIC, OverrideReason.CARDIAC_ISCHAEMIA,
        OverrideReason.ACTIVE_BLEEDING, OverrideReason.HAEMODYNAMIC_INSTABILITY},
    ComponentType.PLATELETS: _CLINICIAN | {
        OverrideReason.PLATELET_DYSFUNCTION, OverrideReason.ANTIPLATELET_THERAPY,
        OverrideReason.ACTIVE_BLEEDING},
    ComponentType.PLASMA: _CLINICIAN,
    ComponentType.CRYOPRECIPITATE: _CLINICIAN | {OverrideReason.ACTIVE_BLEEDING},
}


def standing_for(decision: ThresholdDecision) -> IndicationStanding:
    """Indicated/borderline/not from the exact threshold alone."""
    policy, value = decision.policy, decision.measurement
    if policy.trigger is Trigger.ALWAYS:
        return IndicationStanding.INDICATED
    if policy.trigger is Trigger.NEVER:
        return IndicationStanding.NOT_INDICATED
    if policy.trigger is Trigger.CONSIDER:
        return IndicationStanding.BORDERLINE
    if policy.threshold is None:  # below/above always carry one
        reject("threshold policy carries no threshold", "threshold_missing")
    if policy.trigger is Trigger.ABOVE:
        return (IndicationStanding.INDICATED if value > policy.threshold
                else IndicationStanding.BORDERLINE if value == policy.threshold
                else IndicationStanding.NOT_INDICATED)
    upper = policy.band_upper or policy.threshold
    return (IndicationStanding.INDICATED if value < policy.threshold
            else IndicationStanding.BORDERLINE if value <= upper
            else IndicationStanding.NOT_INDICATED)


def _ceil_div(numerator: Fraction, denominator: Fraction) -> int:
    quotient = numerator / denominator
    return -(-quotient.numerator // quotient.denominator)


def _estimated_units(decision: ThresholdDecision) -> tuple[int, int | None]:
    """Units to target at the expected rise, and plasma dose in mL."""
    policy, value = decision.policy, decision.measurement
    if decision.is_plasma:
        if decision.weight_grams is None:  # validation requires it
            reject("plasma dose needs a recorded weight", "weight_missing")
        dose_ml = _ceil_div(Fraction(PLASMA_DOSE_ML_PER_KG * decision.weight_grams, 1000),
                            Fraction(1))
        return _ceil_div(Fraction(dose_ml), Fraction(PLASMA_UNIT_ML)), dose_ml
    if policy.target is None:
        reject("threshold policy carries no target", "threshold_target_missing")
    rise = {ComponentType.RED_CELLS: Fraction(HB_RISE_PER_UNIT_G_L),
            ComponentType.PLATELETS: Fraction(PLATELET_RISE_PER_DOSE),
            ComponentType.CRYOPRECIPITATE: FIBRINOGEN_RISE_PER_POOL}[decision.component_type]
    return max(1, _ceil_div(policy.target - value, rise)), None


def _dose_bounds(decision: ThresholdDecision, estimated: int) -> tuple[int, int]:
    """Exact appropriate unit range when transfusion is indicated."""
    if decision.context in (ThresholdContext.ACTIVE_BLEEDING,
                            ThresholdContext.HAEMODYNAMIC_INSTABILITY,
                            ThresholdContext.MASSIVE_TRANSFUSION):
        return 1, MAX_UNITS[decision.component_type]
    if decision.is_plasma:
        return _ceil_div(Fraction(estimated), Fraction(2)), estimated
    return 1, estimated


def _single_unit_compliant(decision: ThresholdDecision) -> bool:
    if decision.is_plasma or decision.units_given <= 1:
        return True
    return decision.reassessed_between_units or decision.context in _SINGLE_UNIT_EXEMPT


def _override_valid(decision: ThresholdDecision, *, giving: bool) -> bool:
    reason = decision.override_reason
    if reason is OverrideReason.NONE:
        return False
    if not giving:
        return reason in _WITHHOLDING_OVERRIDES
    if decision.context is ThresholdContext.PLASMA_VOLUME_EXPANSION:
        return False  # no justification makes volume expansion appropriate
    if reason is OverrideReason.PCC_UNAVAILABLE:
        return decision.context is ThresholdContext.WARFARIN_REVERSAL
    return reason in _GIVING_OVERRIDES[decision.component_type]


@dataclass(frozen=True)
class ThresholdAssessment(Reasoned):
    """Derived verdict for one decision; never stored, always re-read."""

    standing: IndicationStanding
    classification: Appropriateness
    threshold: Fraction | None
    band_upper: Fraction | None
    target: Fraction | None
    measurement: Fraction
    margin: Fraction | None  # signed toward indication; None if no line
    recommended_units_now: int
    estimated_units_to_target: int
    minimum_units: int
    maximum_units: int
    recommended_dose_ml: int | None
    single_unit_compliant: bool
    reassess_after_minutes: int
    reassess_by_minutes: int
    reassessment_lab: str
    guidance: str

    @property
    def inappropriate(self) -> bool:
        return self.classification is Appropriateness.INAPPROPRIATE


def _override_verdict(valid: bool) -> Appropriateness:
    return (Appropriateness.APPROPRIATE_WITH_OVERRIDE if valid
            else Appropriateness.INAPPROPRIATE)


def _classify(decision: ThresholdDecision, standing: IndicationStanding,
              bounds: tuple[int, int], single_ok: bool) -> tuple[Appropriateness, list[str]]:
    units, reasons = decision.units_given, [f"standing_{standing.value}"]
    override = decision.override_reason.value
    if units and not single_ok:
        verdict, extra = Appropriateness.INAPPROPRIATE, ["multiple_units_without_reassessment"]
    elif standing is IndicationStanding.INDICATED and not units:
        valid = _override_valid(decision, giving=False)
        verdict = _override_verdict(valid)
        extra = ["withheld_with_override", override] if valid else ["indicated_but_withheld"]
    elif standing is IndicationStanding.INDICATED and units < bounds[0]:
        verdict, extra = Appropriateness.INAPPROPRIATE, ["dose_below_minimum"]
    elif standing is IndicationStanding.INDICATED and units > bounds[1]:
        verdict, extra = Appropriateness.INAPPROPRIATE, ["dose_above_maximum"]
    elif standing is IndicationStanding.INDICATED:
        verdict, extra = Appropriateness.APPROPRIATE, ["indicated_and_given"]
    elif standing is IndicationStanding.NOT_INDICATED and not units:
        verdict, extra = Appropriateness.APPROPRIATE, ["not_indicated_and_withheld"]
    elif standing is IndicationStanding.NOT_INDICATED:
        valid = _override_valid(decision, giving=True)
        verdict = _override_verdict(valid)
        extra = ["given_with_override", override] if valid else ["given_above_threshold"]
    elif _override_valid(decision, giving=bool(units)):
        # Borderline: either course is defensible; a documented
        # override makes it fully appropriate, bare stays borderline.
        verdict = Appropriateness.APPROPRIATE_WITH_OVERRIDE
        extra = [f"borderline_{'given' if units else 'withheld'}_with_override", override]
    else:
        verdict, extra = Appropriateness.BORDERLINE, ["borderline_reassess"]
    return verdict, [*reasons, *extra]

_GUIDANCE = {
    Appropriateness.APPROPRIATE: "decision matches the threshold policy",
    Appropriateness.APPROPRIATE_WITH_OVERRIDE:
        "departure from threshold is justified and captured",
    Appropriateness.BORDERLINE:
        "at the threshold/consider band: reassess symptoms and repeat measurement",
    Appropriateness.INAPPROPRIATE:
        "decision conflicts with the threshold policy; review before proceeding",
}


def assess_decision(decision: ThresholdDecision) -> ThresholdAssessment:
    """Classify one decision exactly: standing, dose, single-unit, override."""
    checked = validate_decision(decision)
    policy, standing = checked.policy, standing_for(checked)
    estimated, dose_ml = _estimated_units(checked)
    bounds = _dose_bounds(checked, estimated)
    single_ok = _single_unit_compliant(checked)
    classification, reasons = _classify(checked, standing, bounds, single_ok)
    if checked.units_given == 1:
        reasons.append("single_unit")
    elif checked.units_given > 1 and single_ok:
        reasons.append("reassessed_between_units" if checked.reassessed_between_units
                       else "multiple_units_under_exception")
    margin = None
    if policy.threshold is not None and policy.trigger in (Trigger.BELOW, Trigger.CONSIDER):
        margin = policy.threshold - checked.measurement
    elif policy.threshold is not None and policy.trigger is Trigger.ABOVE:
        margin = checked.measurement - policy.threshold
    after, by, lab = REASSESSMENT[checked.component_type]
    recommended = (estimated if checked.is_plasma else 1) \
        if standing is IndicationStanding.INDICATED else 0
    return ThresholdAssessment(
        standing, classification, policy.threshold, policy.band_upper, policy.target,
        checked.measurement, margin, recommended, estimated, bounds[0], bounds[1],
        dose_ml, single_ok, after, by, lab, _GUIDANCE[classification],
        reason_codes=tuple(reasons))
