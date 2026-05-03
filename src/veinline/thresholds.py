"""Clinical transfusion threshold decision support.

One decision judges one component against the exact policy threshold
for its indication/procedure: haemoglobin g/L (restrictive 70,
cardiac/orthopaedic/cardiovascular 80, acute coronary syndrome a
consider band of 80-90), platelets x10^9/L by procedure, plasma by
INR, cryoprecipitate by fibrinogen g/L. The line itself never
triggers: exactly at a threshold is borderline (reassess), below it
(above for INR) indicated. Verdicts derive from stored inputs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_exact_in_band,
    require_identifier,
    require_int_range,
    require_text,
)

MIN_OVERRIDE_JUSTIFICATION_CHARS = 10
PLASMA_DOSE_ML_PER_KG = 15
PLASMA_UNIT_ML = 250
# Expected rise from one unit/dose/pool, the exact divisor behind
# every estimated-units-to-target figure below.
HB_RISE_PER_UNIT_G_L = 10
PLATELET_RISE_PER_DOSE = 30
FIBRINOGEN_RISE_PER_POOL = Fraction(1, 2)


class ThresholdContext(ParseableEnum):
    """Indication (red cells/plasma/cryo) or procedure (platelets)."""

    STABLE_RESTRICTIVE = "stable_restrictive"
    CARDIAC_SURGERY = "cardiac_surgery"
    ORTHOPAEDIC_SURGERY = "orthopaedic_surgery"
    CARDIOVASCULAR_DISEASE = "cardiovascular_disease"
    ACUTE_CORONARY_SYNDROME = "acute_coronary_syndrome"
    SYMPTOMATIC_ANAEMIA = "symptomatic_anaemia"
    ACTIVE_BLEEDING = "active_bleeding"
    HAEMODYNAMIC_INSTABILITY = "haemodynamic_instability"
    PROPHYLAXIS = "prophylaxis"
    PROPHYLAXIS_HIGH_RISK = "prophylaxis_high_risk"
    CENTRAL_VENOUS_CATHETER = "central_venous_catheter"
    LUMBAR_PUNCTURE = "lumbar_puncture"
    MAJOR_SURGERY = "major_surgery"
    NEUROSURGERY = "neurosurgery"
    POSTERIOR_EYE_SURGERY = "posterior_eye_surgery"
    PLATELET_ACTIVE_BLEEDING = "platelet_active_bleeding"
    INTRACRANIAL_BLEEDING = "intracranial_bleeding"
    PLATELET_DYSFUNCTION = "platelet_dysfunction"
    PLASMA_ACTIVE_BLEEDING = "plasma_active_bleeding"
    PLASMA_PRE_PROCEDURE = "plasma_pre_procedure"
    MASSIVE_TRANSFUSION = "massive_transfusion"
    WARFARIN_REVERSAL = "warfarin_reversal"
    INR_CORRECTION_WITHOUT_BLEEDING = "inr_correction_without_bleeding"
    PLASMA_VOLUME_EXPANSION = "plasma_volume_expansion"
    FIBRINOGEN_BLEEDING = "fibrinogen_bleeding"
    OBSTETRIC_BLEEDING = "obstetric_bleeding"
    FIBRINOGEN_CARDIAC_SURGERY = "fibrinogen_cardiac_surgery"
    TRAUMA_BLEEDING = "trauma_bleeding"


class OverrideReason(ParseableEnum):
    """Why a decision departs from the threshold, captured verbatim."""

    NONE = "none"
    SYMPTOMATIC = "symptomatic"
    CARDIAC_ISCHAEMIA = "cardiac_ischaemia"
    ACTIVE_BLEEDING = "active_bleeding"
    HAEMODYNAMIC_INSTABILITY = "haemodynamic_instability"
    PLATELET_DYSFUNCTION = "platelet_dysfunction"
    ANTIPLATELET_THERAPY = "antiplatelet_therapy"
    PCC_UNAVAILABLE = "pcc_unavailable"
    PATIENT_REFUSAL = "patient_refusal"
    PALLIATIVE_CARE = "palliative_care"
    CLINICIAN_JUDGEMENT = "clinician_judgement"


class Trigger(ParseableEnum):
    BELOW = "below"  # indicated strictly below the threshold
    ABOVE = "above"  # indicated strictly above it (INR)
    ALWAYS = "always"  # physiology/ratio-driven, number lags the loss
    NEVER = "never"  # no threshold makes this indication appropriate
    CONSIDER = "consider"  # borderline by construction (PCC first)


@dataclass(frozen=True)
class ThresholdPolicy:
    """Exact threshold, consider-band top, and post target for a context."""

    component_type: ComponentType
    measurement: str  # decision field the threshold judges
    trigger: Trigger
    threshold: Fraction | None
    band_upper: Fraction | None  # top of the consider band, if wider
    target: Fraction | None  # aim after transfusion
    unit_label: str


_MEASURED = {ComponentType.RED_CELLS: ("hb_g_l", "g/L"),
             ComponentType.PLATELETS: ("platelet_count", "x10^9/L"),
             ComponentType.PLASMA: ("inr", "INR"),
             ComponentType.CRYOPRECIPITATE: ("fibrinogen_g_l", "g/L")}


def _policy(component: ComponentType, trigger: Trigger,
            threshold: int | Fraction | None, target: int | Fraction | None,
            band_upper: int | None = None) -> ThresholdPolicy:
    measurement, unit = _MEASURED[component]
    exact = None if threshold is None else Fraction(threshold)
    return ThresholdPolicy(component, measurement, trigger, exact,
                           None if band_upper is None else Fraction(band_upper),
                           None if target is None else Fraction(target), unit)


_RBC, _PLT = ComponentType.RED_CELLS, ComponentType.PLATELETS
_FFP, _CRYO = ComponentType.PLASMA, ComponentType.CRYOPRECIPITATE
_B, _A = Trigger.BELOW, Trigger.ABOVE
_C = ThresholdContext

POLICIES: dict[ThresholdContext, ThresholdPolicy] = {
    _C.STABLE_RESTRICTIVE: _policy(_RBC, _B, 70, 80),
    _C.CARDIAC_SURGERY: _policy(_RBC, _B, 80, 90),
    _C.ORTHOPAEDIC_SURGERY: _policy(_RBC, _B, 80, 90),
    _C.CARDIOVASCULAR_DISEASE: _policy(_RBC, _B, 80, 90),
    _C.ACUTE_CORONARY_SYNDROME: _policy(_RBC, _B, 80, 90, 90),
    _C.SYMPTOMATIC_ANAEMIA: _policy(_RBC, _B, 80, 90),
    _C.ACTIVE_BLEEDING: _policy(_RBC, Trigger.ALWAYS, None, 80),
    _C.HAEMODYNAMIC_INSTABILITY: _policy(_RBC, Trigger.ALWAYS, None, 80),
    _C.PROPHYLAXIS: _policy(_PLT, _B, 10, 20),
    _C.PROPHYLAXIS_HIGH_RISK: _policy(_PLT, _B, 20, 30),
    _C.CENTRAL_VENOUS_CATHETER: _policy(_PLT, _B, 20, 30),
    _C.LUMBAR_PUNCTURE: _policy(_PLT, _B, 40, 50),
    _C.MAJOR_SURGERY: _policy(_PLT, _B, 50, 75),
    _C.NEUROSURGERY: _policy(_PLT, _B, 100, 125),
    _C.POSTERIOR_EYE_SURGERY: _policy(_PLT, _B, 100, 125),
    _C.PLATELET_ACTIVE_BLEEDING: _policy(_PLT, _B, 50, 75),
    _C.INTRACRANIAL_BLEEDING: _policy(_PLT, _B, 100, 125),
    _C.PLATELET_DYSFUNCTION: _policy(_PLT, Trigger.ALWAYS, None, 75),
    _C.PLASMA_ACTIVE_BLEEDING: _policy(_FFP, _A, Fraction(3, 2), Fraction(3, 2)),
    _C.PLASMA_PRE_PROCEDURE: _policy(_FFP, _A, Fraction(3, 2), Fraction(3, 2)),
    _C.MASSIVE_TRANSFUSION: _policy(_FFP, Trigger.ALWAYS, None, Fraction(3, 2)),
    _C.WARFARIN_REVERSAL: _policy(_FFP, Trigger.CONSIDER, Fraction(3, 2),
                                  Fraction(3, 2)),
    _C.INR_CORRECTION_WITHOUT_BLEEDING: _policy(_FFP, Trigger.NEVER, None, None),
    _C.PLASMA_VOLUME_EXPANSION: _policy(_FFP, Trigger.NEVER, None, None),
    _C.FIBRINOGEN_BLEEDING: _policy(_CRYO, _B, Fraction(3, 2), 2),
    _C.OBSTETRIC_BLEEDING: _policy(_CRYO, _B, 2, Fraction(5, 2)),
    _C.FIBRINOGEN_CARDIAC_SURGERY: _policy(_CRYO, _B, Fraction(3, 2), 2),
    _C.TRAUMA_BLEEDING: _policy(_CRYO, _B, Fraction(3, 2), 2),
}

# Units mean red-cell units, platelet adult therapeutic doses, plasma
# units, or cryoprecipitate pools; caps keep a typo from recording 200.
MAX_UNITS = {_RBC: 20, _PLT: 10, _FFP: 20, _CRYO: 10}
MEASUREMENT_FIELDS = tuple(field for field, _ in _MEASURED.values())


@dataclass(frozen=True)
class ThresholdDecision(Noted):
    """One threshold judgement: inputs frozen, verdict derived."""

    decision_id: str
    patient_ref: str
    component_type: ComponentType
    context: ThresholdContext
    hb_g_l: int | None
    platelet_count: int | None
    inr: Fraction | None
    fibrinogen_g_l: Fraction | None
    weight_grams: int | None
    units_given: int  # zero is a decision to withhold, judged alike
    reassessed_between_units: bool
    override_reason: OverrideReason
    override_justification: str
    decided_at: datetime
    recorded_by: str

    @property
    def policy(self) -> ThresholdPolicy:
        return POLICIES[self.context]

    @property
    def measurement(self) -> Fraction:
        """The judged value, exact, whichever field the context names."""
        value = getattr(self, self.policy.measurement)
        return Fraction(value)


def _validate_measurement(decision: ThresholdDecision) -> None:
    policy = decision.policy
    if policy.component_type is not decision.component_type:
        reject(f"context {decision.context.value} judges "
               f"{policy.component_type.value}, not {decision.component_type.value}",
               "context_component_mismatch")
    for field in MEASUREMENT_FIELDS:
        present = getattr(decision, field) is not None
        if field == policy.measurement and not present:
            reject(f"{field} is required for {decision.context.value}",
                   f"missing_{field}")
        if field != policy.measurement and present:
            reject(f"{field} does not judge {decision.context.value}",
                   "measurement_not_applicable")
    if decision.hb_g_l is not None:
        require_int_range(decision.hb_g_l, "hb_g_l", minimum=20, maximum=200)
    if decision.platelet_count is not None:
        require_int_range(decision.platelet_count, "platelet_count",
                          minimum=0, maximum=2000)
    if decision.inr is not None:
        require_exact_in_band(decision.inr, "inr", (Fraction(1, 2), Fraction(20)))
    if decision.fibrinogen_g_l is not None:
        require_exact_in_band(decision.fibrinogen_g_l, "fibrinogen_g_l",
                              (Fraction(0), Fraction(10)))


def _validate_weight_and_units(decision: ThresholdDecision) -> None:
    if decision.component_type is ComponentType.PLASMA:
        if decision.weight_grams is None:
            reject("weight is required to dose plasma at 15 mL/kg", "missing_weight")
        require_int_range(decision.weight_grams, "weight_grams",
                          minimum=3_000, maximum=300_000)
    elif decision.weight_grams is not None:
        reject("weight only doses plasma decisions", "weight_not_applicable")
    require_int_range(decision.units_given, "units_given", minimum=0,
                      maximum=MAX_UNITS[decision.component_type])
    if decision.reassessed_between_units and decision.units_given <= 1:
        reject("reassessment between units needs more than one unit",
               "reassessment_without_units")


def _validate_override(decision: ThresholdDecision) -> str:
    justification = decision.override_justification.strip()
    if decision.override_reason is OverrideReason.NONE:
        if justification:
            reject("justification without an override reason is not captured",
                   "justification_without_override")
    elif len(justification) < MIN_OVERRIDE_JUSTIFICATION_CHARS:
        reject(f"override {decision.override_reason.value} requires a justification "
               f"of at least {MIN_OVERRIDE_JUSTIFICATION_CHARS} characters",
               "override_justification_required")
    return justification


def validate_decision(decision: ThresholdDecision) -> ThresholdDecision:
    """Return the normalised decision, refusing incoherent inputs."""
    _validate_measurement(decision)
    _validate_weight_and_units(decision)
    justification = _validate_override(decision)
    require_aware(decision.decided_at)
    return cleaned_record(decision, decision_id=require_identifier,
                          patient_ref=require_identifier,
                          recorded_by=(require_text, "actor"),
                          override_justification=justification)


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
_GIVING_OVERRIDES = {
    ComponentType.RED_CELLS: frozenset({
        OverrideReason.SYMPTOMATIC, OverrideReason.CARDIAC_ISCHAEMIA,
        OverrideReason.ACTIVE_BLEEDING, OverrideReason.HAEMODYNAMIC_INSTABILITY,
        OverrideReason.CLINICIAN_JUDGEMENT}),
    ComponentType.PLATELETS: frozenset({
        OverrideReason.PLATELET_DYSFUNCTION, OverrideReason.ANTIPLATELET_THERAPY,
        OverrideReason.ACTIVE_BLEEDING, OverrideReason.CLINICIAN_JUDGEMENT}),
    ComponentType.PLASMA: frozenset({OverrideReason.CLINICIAN_JUDGEMENT}),
    ComponentType.CRYOPRECIPITATE: frozenset({
        OverrideReason.ACTIVE_BLEEDING, OverrideReason.CLINICIAN_JUDGEMENT}),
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
    assert policy.threshold is not None  # below/above always carry one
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
    if decision.component_type is ComponentType.PLASMA:
        assert decision.weight_grams is not None  # validation requires it
        dose_ml = _ceil_div(Fraction(PLASMA_DOSE_ML_PER_KG * decision.weight_grams, 1000),
                            Fraction(1))
        return _ceil_div(Fraction(dose_ml), Fraction(PLASMA_UNIT_ML)), dose_ml
    assert policy.target is not None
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
    if decision.component_type is ComponentType.PLASMA:
        return _ceil_div(Fraction(estimated), Fraction(2)), estimated
    return 1, estimated


def _single_unit_compliant(decision: ThresholdDecision) -> bool:
    if decision.component_type is ComponentType.PLASMA or decision.units_given <= 1:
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


def _classify(decision: ThresholdDecision, standing: IndicationStanding,
              bounds: tuple[int, int], single_ok: bool) -> tuple[Appropriateness, list[str]]:
    units, reasons = decision.units_given, [f"standing_{standing.value}"]
    override = decision.override_reason.value
    if units and not single_ok:
        verdict, extra = Appropriateness.INAPPROPRIATE, ["multiple_units_without_reassessment"]
    elif standing is IndicationStanding.INDICATED and not units:
        valid = _override_valid(decision, giving=False)
        verdict = (Appropriateness.APPROPRIATE_WITH_OVERRIDE if valid
                   else Appropriateness.INAPPROPRIATE)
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
        verdict = (Appropriateness.APPROPRIATE_WITH_OVERRIDE if valid
                   else Appropriateness.INAPPROPRIATE)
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
    recommended = (estimated if checked.component_type is ComponentType.PLASMA else 1) \
        if standing is IndicationStanding.INDICATED else 0
    return ThresholdAssessment(
        standing, classification, policy.threshold, policy.band_upper, policy.target,
        checked.measurement, margin, recommended, estimated, bounds[0], bounds[1],
        dose_ml, single_ok, after, by, lab, _GUIDANCE[classification],
        reason_codes=tuple(reasons))
