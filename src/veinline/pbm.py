"""Patient blood management: pre-operative anaemia and its treatment.

Haemoglobin is an exact ``Fraction`` of g/dL, never a float and never
g/L: a screening sitting on a threshold must classify the same way on
every machine, and a value typed in g/L (``120``) is refused as
implausible instead of being read as a lethal haemoglobin. Policy
lines, documented here and nowhere else:

===========  ========  ========  ============
sex          anaemic   moderate  severe
===========  ========  ========  ============
female       < 12      < 11      < 8
male         < 13      < 12      < 8
unspecified  < 13      < 12      < 8
===========  ========  ========  ============

Mild anaemia runs from the moderate line to the anaemic line. An
unspecified sex takes the male lines, the cautious reading: no
patient is called non-anaemic on an assumption about their sex. The
optimisation target is higher than the anaemia line where surgery
will spend blood: 13 g/dL for major procedures, 13.5 for cardiac
surgery (cardiopulmonary bypass haemodilutes), and the anaemia line
itself for minor procedures. Pre-operative iron deficiency is
ferritin below 30 ng/mL, the line below which stores cannot fund
erythropoiesis for surgical blood loss even when haemoglobin is
still normal.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.ferritin import require_plausible_ferritin
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text

MIN_PLAUSIBLE_HB_G_DL = Fraction(2)
MAX_PLAUSIBLE_HB_G_DL = Fraction(22)
IRON_DEFICIENT_FERRITIN_BELOW = Fraction(30)
# Oral iron needs roughly four weeks to move haemoglobin; inside
# that window intravenous iron is the route that can still work.
ORAL_IRON_MIN_DAYS = 28
# Below this haemoglobin oral iron cannot close the gap reliably.
IV_IRON_HB_BELOW = Fraction(10)


class ProcedureCategory(ParseableEnum):
    MINOR = "minor"
    MAJOR_ORTHOPAEDIC = "major_orthopaedic"
    CARDIAC = "cardiac"
    MAJOR_ABDOMINAL = "major_abdominal"
    VASCULAR = "vascular"
    OBSTETRIC = "obstetric"

    @property
    def txa_indicated(self) -> bool:
        """Antifibrinolytic prophylaxis is for expected blood loss."""
        return self is not ProcedureCategory.MINOR

    @property
    def salvage_eligible(self) -> bool:
        """Cell salvage suits a clean field with large expected loss."""
        return self in (ProcedureCategory.CARDIAC, ProcedureCategory.VASCULAR,
                        ProcedureCategory.MAJOR_ORTHOPAEDIC)

    def target_hb(self, sex: Sex) -> Fraction:
        if self is ProcedureCategory.CARDIAC:
            return Fraction(27, 2)
        if self is ProcedureCategory.MINOR:
            return anaemia_threshold(sex)
        return Fraction(13)


class AnaemiaSeverity(ParseableEnum):
    NONE = "none"
    MILD = "mild"
    MODERATE = "moderate"
    SEVERE = "severe"

    @property
    def anaemic(self) -> bool:
        return self is not AnaemiaSeverity.NONE


@dataclass(frozen=True)
class AnaemiaThresholds:
    anaemic_below: Fraction
    moderate_below: Fraction
    severe_below: Fraction = Fraction(8)


_THRESHOLDS = {Sex.FEMALE: AnaemiaThresholds(Fraction(12), Fraction(11)),
               Sex.MALE: AnaemiaThresholds(Fraction(13), Fraction(12)),
               Sex.UNSPECIFIED: AnaemiaThresholds(Fraction(13), Fraction(12))}


def anaemia_threshold(sex: Sex) -> Fraction:
    return _THRESHOLDS[sex].anaemic_below


def classify_anaemia(hb_g_dl: Fraction, sex: Sex) -> AnaemiaSeverity:
    lines = _THRESHOLDS[sex]
    if hb_g_dl < lines.severe_below:
        return AnaemiaSeverity.SEVERE
    if hb_g_dl < lines.moderate_below:
        return AnaemiaSeverity.MODERATE
    if hb_g_dl < lines.anaemic_below:
        return AnaemiaSeverity.MILD
    return AnaemiaSeverity.NONE


def parse_hb(text: str) -> Fraction:
    """Parse an exact g/dL value such as ``11.5``; floats never enter."""
    try:
        value = Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"haemoglobin {text!r} is not a number of g/dL", "bad_haemoglobin")
    return require_plausible_hb(value)


def require_plausible_hb(value: Fraction) -> Fraction:
    if not isinstance(value, Fraction):
        reject("haemoglobin must be an exact Fraction of g/dL", "haemoglobin_not_exact")
    if not MIN_PLAUSIBLE_HB_G_DL <= value <= MAX_PLAUSIBLE_HB_G_DL:
        reject(f"haemoglobin {value} g/dL is outside the recordable range "
               f"{MIN_PLAUSIBLE_HB_G_DL}..{MAX_PLAUSIBLE_HB_G_DL}", "implausible_haemoglobin")
    return value


@dataclass(frozen=True)
class PreopScreening:
    """One pre-operative anaemia screen for one opaque patient."""

    screening_id: str
    patient_ref: str
    sex: Sex
    procedure: ProcedureCategory
    haemoglobin_g_dl: Fraction
    screened_on: date
    recorded_by: str
    ferritin_ng_ml: Fraction | None = None
    surgery_on: date | None = None
    weight_grams: int | None = None
    notes: str = ""

    @property
    def severity(self) -> AnaemiaSeverity:
        return classify_anaemia(self.haemoglobin_g_dl, self.sex)

    @property
    def anaemic(self) -> bool:
        return self.severity.anaemic

    @property
    def target_hb_g_dl(self) -> Fraction:
        return self.procedure.target_hb(self.sex)

    @property
    def meets_target(self) -> bool:
        return self.haemoglobin_g_dl >= self.target_hb_g_dl

    @property
    def iron_deficient(self) -> bool | None:
        """None when ferritin was not measured: unknown, not adequate."""
        if self.ferritin_ng_ml is None:
            return None
        return self.ferritin_ng_ml < IRON_DEFICIENT_FERRITIN_BELOW

    @property
    def optimisation_needed(self) -> bool:
        return not self.meets_target or self.iron_deficient is True

    @property
    def days_to_surgery(self) -> int | None:
        if self.surgery_on is None:
            return None
        return (self.surgery_on - self.screened_on).days


def validate_screening(screening: PreopScreening, *, today: date) -> PreopScreening:
    """Return a normalised screening, refusing incoherent captures."""
    require_plausible_hb(screening.haemoglobin_g_dl)
    if screening.ferritin_ng_ml is not None:
        require_plausible_ferritin(screening.ferritin_ng_ml)
    if screening.screened_on > today:
        reject(f"screened_on {screening.screened_on.isoformat()} is in the future",
               "future_screened_on")
    if screening.surgery_on is not None and screening.surgery_on < screening.screened_on:
        reject("surgery_on is before screened_on", "surgery_before_screening")
    if screening.weight_grams is not None:
        require_int_range(screening.weight_grams, "weight_grams", minimum=30_000,
                          maximum=300_000)
    ident = require_identifier
    return replace(screening, screening_id=ident(screening.screening_id, "screening_id"),
                   patient_ref=ident(screening.patient_ref, "patient_ref"),
                   recorded_by=require_text(screening.recorded_by, "actor"),
                   notes=screening.notes.strip())


class IronAction(ParseableEnum):
    NONE = "none"
    ORAL = "oral"
    INTRAVENOUS = "intravenous"
    REFERRAL = "referral"
    MEASURE_FERRITIN = "measure_ferritin"


@dataclass(frozen=True)
class IronTherapyRecommendation:
    """The standing iron plan for one screening; dose is elemental
    iron for oral therapy and total infused iron for intravenous."""

    action: IronAction
    preparation: str
    dose_mg: int
    doses_per_week: int
    duration_days: int
    reason_code: str
    iron_deficit_mg: Fraction | None = None


def _iv_dose_mg(screening: PreopScreening) -> tuple[int, Fraction | None]:
    """Ganzoni deficit rounded up to 100 mg, one infusion capped.

    Deficit = weight(kg) x (target - actual Hb) x 2.4 + 500 mg for
    stores, exact throughout; without a weight the standard 1000 mg
    infusion is recommended and no deficit is invented.
    """
    if screening.weight_grams is None:
        return 1000, None
    gap = max(Fraction(0), screening.target_hb_g_dl - screening.haemoglobin_g_dl)
    deficit = Fraction(screening.weight_grams, 1000) * gap * Fraction(12, 5) + 500
    rounded = math.ceil(deficit / 100) * 100
    return min(1000, max(500, rounded)), deficit


def recommend_iron(screening: PreopScreening, *, oral_intolerant: bool = False
                   ) -> IronTherapyRecommendation:
    """Iron action for one screening, by severity, stores, and time.

    Severe anaemia is a referral whatever the ferritin; anaemia
    without iron deficiency needs investigation, not iron; unknown
    ferritin must be measured before iron is prescribed; and iron
    deficiency takes the oral route only when there is time for it
    to work and the patient can tolerate it.
    """
    if screening.severity is AnaemiaSeverity.SEVERE:
        return IronTherapyRecommendation(IronAction.REFERRAL, "none", 0, 0, 0,
                                          "severe_anaemia_referral")
    if not screening.optimisation_needed:
        return IronTherapyRecommendation(IronAction.NONE, "none", 0, 0, 0, "meets_target")
    if screening.iron_deficient is None:
        return IronTherapyRecommendation(IronAction.MEASURE_FERRITIN, "none", 0, 0, 0,
                                          "ferritin_not_measured")
    if not screening.iron_deficient:
        return IronTherapyRecommendation(IronAction.REFERRAL, "none", 0, 0, 0,
                                          "anaemia_without_iron_deficiency")
    days = screening.days_to_surgery
    intravenous = (oral_intolerant or screening.haemoglobin_g_dl < IV_IRON_HB_BELOW
                   or (days is not None and days < ORAL_IRON_MIN_DAYS))
    if intravenous:
        dose, deficit = _iv_dose_mg(screening)
        reason = ("oral_intolerant" if oral_intolerant else
                  "insufficient_time_for_oral_iron" if days is not None
                  and days < ORAL_IRON_MIN_DAYS else "haemoglobin_below_10")
        return IronTherapyRecommendation(IronAction.INTRAVENOUS, "ferric_carboxymaltose",
                                          dose, 0, 1, reason, deficit)
    return IronTherapyRecommendation(IronAction.ORAL, "ferrous_sulfate", 65, 3,
                                      42 if screening.anaemic else 28,
                                      "iron_deficiency_with_time_for_oral")


class TxaContraindication(ParseableEnum):
    TXA_ALLERGY = "txa_allergy"
    ACTIVE_THROMBOEMBOLISM = "active_thromboembolism"
    DISSEMINATED_INTRAVASCULAR_COAGULATION = "disseminated_intravascular_coagulation"
    SUBARACHNOID_HAEMORRHAGE = "subarachnoid_haemorrhage"
    SEIZURE_HISTORY = "seizure_history"
    ACQUIRED_COLOUR_VISION_DEFECT = "acquired_colour_vision_defect"
    THROMBOEMBOLISM_HISTORY = "thromboembolism_history"
    SEVERE_RENAL_IMPAIRMENT = "severe_renal_impairment"

    @property
    def absolute(self) -> bool:
        """Cautions change the dose or the vigilance, not the decision:
        a past clot is weighed against surgical bleeding, and severe
        renal impairment halves the dose because tranexamic acid is
        renally cleared and accumulates."""
        return self not in (TxaContraindication.THROMBOEMBOLISM_HISTORY,
                            TxaContraindication.SEVERE_RENAL_IMPAIRMENT)


class TxaDecision(ParseableEnum):
    GIVE = "give"
    WITHHOLD = "withhold"
    NOT_INDICATED = "not_indicated"


@dataclass(frozen=True)
class TxaAssessment:
    indicated: bool
    eligible: bool
    decision: TxaDecision
    dose_mg: int
    absolute_contraindications: tuple[str, ...]
    cautions: tuple[str, ...]
    reason_codes: tuple[str, ...]


def _txa_dose_mg(screening: PreopScreening, cautions: tuple[str, ...]) -> int:
    """15 mg/kg capped at 1000 mg, rounded down to a 50 mg step."""
    if screening.weight_grams is None:
        dose = 1000
    else:
        exact = Fraction(screening.weight_grams, 1000) * 15
        dose = min(1000, max(250, math.floor(exact / 50) * 50))
    if TxaContraindication.SEVERE_RENAL_IMPAIRMENT.value in cautions:
        dose //= 2
    return dose


def assess_txa(screening: PreopScreening,
               contraindications: tuple[str, ...] = ()) -> TxaAssessment:
    """Tranexamic acid eligibility for one screening's procedure."""
    parsed = tuple(dict.fromkeys(TxaContraindication.parse(item)
                                   for item in contraindications))
    absolute = tuple(item.value for item in parsed if item.absolute)
    cautions = tuple(item.value for item in parsed if not item.absolute)
    indicated = screening.procedure.txa_indicated
    if not indicated:
        return TxaAssessment(False, False, TxaDecision.NOT_INDICATED, 0, absolute,
                             cautions, ("procedure_not_indicated",))
    if absolute:
        reasons = tuple(f"contraindicated:{item}" for item in absolute)
        return TxaAssessment(True, False, TxaDecision.WITHHOLD, 0, absolute, cautions, reasons)
    reasons = tuple(f"caution:{item}" for item in cautions) or ("eligible",)
    return TxaAssessment(True, True, TxaDecision.GIVE, _txa_dose_mg(screening, cautions),
                         absolute, cautions, reasons)


@dataclass(frozen=True)
class PbmPlan:
    """The recorded bundle plan for one screening: iron, tranexamic
    acid, and whether cell salvage is set up for the procedure."""

    plan_id: str
    screening_id: str
    planned_on: date
    iron_action: IronAction
    iron_preparation: str
    iron_dose_mg: int
    iron_doses_per_week: int
    iron_duration_days: int
    txa_decision: TxaDecision
    txa_dose_mg: int
    txa_contraindications: tuple[str, ...]
    salvage_planned: bool
    planned_by: str
    notes: str = ""


def _validate_iron_plan(plan: PbmPlan) -> None:
    if plan.iron_action is IronAction.ORAL:
        require_int_range(plan.iron_dose_mg, "iron_dose_mg", minimum=10, maximum=200)
        require_int_range(plan.iron_doses_per_week, "iron_doses_per_week", minimum=1,
                          maximum=14)
        require_int_range(plan.iron_duration_days, "iron_duration_days", minimum=7,
                          maximum=180)
        require_text(plan.iron_preparation, "iron_preparation")
    elif plan.iron_action is IronAction.INTRAVENOUS:
        require_int_range(plan.iron_dose_mg, "iron_dose_mg", minimum=100, maximum=2000)
        require_int_range(plan.iron_duration_days, "iron_duration_days", minimum=1, maximum=7)
        if plan.iron_doses_per_week:
            reject("intravenous iron is a single infusion, not doses per week",
                   "iv_iron_doses_per_week")
        require_text(plan.iron_preparation, "iron_preparation")
    elif plan.iron_dose_mg or plan.iron_doses_per_week or plan.iron_duration_days:
        reject(f"{plan.iron_action.value} iron plan carries no dose", "dose_without_iron")


def _validate_txa_plan(plan: PbmPlan, screening: PreopScreening) -> TxaAssessment:
    assessment = assess_txa(screening, plan.txa_contraindications)
    if plan.txa_decision is TxaDecision.GIVE:
        if not assessment.indicated:
            reject("tranexamic acid is not indicated for this procedure", "txa_not_indicated")
        if not assessment.eligible:
            reject("tranexamic acid is contraindicated: "
                   + ", ".join(assessment.absolute_contraindications), "txa_contraindicated")
        require_int_range(plan.txa_dose_mg, "txa_dose_mg", minimum=250, maximum=2000)
    elif plan.txa_dose_mg:
        reject(f"{plan.txa_decision.value} tranexamic acid carries no dose",
               "dose_without_txa")
    elif plan.txa_decision is TxaDecision.NOT_INDICATED and assessment.indicated:
        reject("tranexamic acid is indicated here; record withhold with a reason instead",
               "txa_indicated_not_given")
    elif (plan.txa_decision is TxaDecision.WITHHOLD and assessment.indicated
          and not plan.txa_contraindications and not plan.notes.strip()):
        reject("withholding indicated tranexamic acid requires a contraindication or notes",
               "withhold_without_reason")
    return assessment


def validate_plan(plan: PbmPlan, screening: PreopScreening, *, today: date) -> PbmPlan:
    """Return a normalised plan, refusing incoherent bundle decisions."""
    if plan.planned_on > today:
        reject(f"planned_on {plan.planned_on.isoformat()} is in the future", "future_planned_on")
    if plan.planned_on < screening.screened_on:
        reject("planned_on is before the screening it plans for", "plan_before_screening")
    _validate_iron_plan(plan)
    assessment = _validate_txa_plan(plan, screening)
    contraindications = assessment.absolute_contraindications + assessment.cautions
    ident = require_identifier
    return replace(plan, plan_id=ident(plan.plan_id, "plan_id"),
                   screening_id=ident(plan.screening_id, "screening_id"),
                   iron_preparation=plan.iron_preparation.strip().lower() or "none",
                   txa_contraindications=contraindications,
                   planned_by=require_text(plan.planned_by, "actor"),
                   notes=plan.notes.strip())
