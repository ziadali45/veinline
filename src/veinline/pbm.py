"""Patient blood management: bundle plan, salvage, and episodes.

Pre-operative anaemia screening (thresholds, classification, and
the screening record) lives in ``veinline.pbm_screening`` and is
re-exported here so existing callers keep working; this module
records the bundle plan for a screening, intra-operative cell
salvage, and transfusion episodes judged against the restrictive
threshold policy.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from veinline.failures import reject
from veinline.pbm_screening import (
    IRON_DEFICIENT_FERRITIN_BELOW,
    MAX_PLAUSIBLE_HB_G_DL,
    MIN_PLAUSIBLE_HB_G_DL,
    AnaemiaSeverity,
    AnaemiaThresholds,
    PreopScreening,
    ProcedureCategory,
    anaemia_threshold,
    classify_anaemia,
    normalised_record,
    parse_hb,
    require_plausible_hb,
    validate_screening,
)
from veinline.records import Noted, Reasoned, RecordedBy
from veinline.validation import ParseableEnum, require_int_range, require_text

# Oral iron needs roughly four weeks to move haemoglobin; inside
# that window intravenous iron is the route that can still work.
ORAL_IRON_MIN_DAYS = 28
# Below this haemoglobin oral iron cannot close the gap reliably.
IV_IRON_HB_BELOW = Fraction(10)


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


def _referral(reason_code: str) -> IronTherapyRecommendation:
    return IronTherapyRecommendation(IronAction.REFERRAL, "none", 0, 0, 0, reason_code)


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
        return _referral("severe_anaemia_referral")
    if not screening.optimisation_needed:
        return IronTherapyRecommendation(IronAction.NONE, "none", 0, 0, 0, "meets_target")
    if screening.iron_deficient is None:
        return IronTherapyRecommendation(IronAction.MEASURE_FERRITIN, "none", 0, 0, 0,
                                          "ferritin_not_measured")
    if not screening.iron_deficient:
        return _referral("anaemia_without_iron_deficiency")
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
class TxaAssessment(Reasoned):
    indicated: bool
    eligible: bool
    decision: TxaDecision
    dose_mg: int
    absolute_contraindications: tuple[str, ...]
    cautions: tuple[str, ...]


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
                             cautions, reason_codes=("procedure_not_indicated",))
    if absolute:
        reasons = tuple(f"contraindicated:{item}" for item in absolute)
        return TxaAssessment(True, False, TxaDecision.WITHHOLD, 0, absolute, cautions,
                             reason_codes=reasons)
    reasons = tuple(f"caution:{item}" for item in cautions) or ("eligible",)
    return TxaAssessment(True, True, TxaDecision.GIVE, _txa_dose_mg(screening, cautions),
                         absolute, cautions, reason_codes=reasons)


@dataclass(frozen=True)
class PbmPlan(Noted):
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


def _validate_iron_plan(plan: PbmPlan) -> None:
    if plan.iron_action in (IronAction.ORAL, IronAction.INTRAVENOUS):
        require_text(plan.iron_preparation, "iron_preparation")
    if plan.iron_action is IronAction.ORAL:
        require_int_range(plan.iron_dose_mg, "iron_dose_mg", minimum=10, maximum=200)
        require_int_range(plan.iron_doses_per_week, "iron_doses_per_week", minimum=1,
                          maximum=14)
        require_int_range(plan.iron_duration_days, "iron_duration_days", minimum=7,
                          maximum=180)
    elif plan.iron_action is IronAction.INTRAVENOUS:
        require_int_range(plan.iron_dose_mg, "iron_dose_mg", minimum=100, maximum=2000)
        require_int_range(plan.iron_duration_days, "iron_duration_days", minimum=1, maximum=7)
        if plan.iron_doses_per_week:
            reject("intravenous iron is a single infusion, not doses per week",
                   "iv_iron_doses_per_week")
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
    normalised = normalised_record(plan, "plan_id", "screening_id", actor_field="planned_by")
    return replace(normalised, iron_preparation=plan.iron_preparation.strip().lower() or "none",
                   txa_contraindications=contraindications)


@dataclass(frozen=True)
class CellSalvageRecord(Noted, RecordedBy):
    """Intra-operative cell salvage for one screening's procedure.

    Volumes only move one way through the machine: what is returned
    to the patient was processed, and what was processed was
    collected. A record with zero returned is a set-up that salvaged
    nothing, which the bundle scores as not delivered.
    """

    salvage_id: str
    screening_id: str
    collected_ml: int
    processed_ml: int
    returned_ml: int
    recorded_on: date

    @property
    def yield_fraction(self) -> Fraction:
        if not self.collected_ml:
            return Fraction(0)
        return Fraction(self.returned_ml, self.collected_ml)

    @property
    def equivalent_units(self) -> Fraction:
        """Returned volume as red-cell units at 250 mL a unit."""
        return Fraction(self.returned_ml, 250)


def validate_salvage(record: CellSalvageRecord, screening: PreopScreening, *,
                     today: date) -> CellSalvageRecord:
    for field, volume in (("collected_ml", record.collected_ml),
                          ("processed_ml", record.processed_ml),
                          ("returned_ml", record.returned_ml)):
        require_int_range(volume, field, minimum=0, maximum=10_000)
    if not record.returned_ml <= record.processed_ml <= record.collected_ml:
        reject("salvage volumes must satisfy returned <= processed <= collected",
               "salvage_volume_order")
    if record.recorded_on > today:
        reject(f"recorded_on {record.recorded_on.isoformat()} is in the future",
               "future_recorded_on")
    if record.recorded_on < screening.screened_on:
        reject("recorded_on is before the screening it belongs to", "salvage_before_screening")
    return normalised_record(record, "salvage_id", "screening_id")


class TransfusionException(ParseableEnum):
    NONE = "none"
    ACTIVE_BLEEDING = "active_bleeding"
    HAEMODYNAMIC_INSTABILITY = "haemodynamic_instability"
    SYMPTOMATIC_ANAEMIA = "symptomatic_anaemia"
    CARDIAC_ISCHAEMIA = "cardiac_ischaemia"

    @property
    def bypasses_threshold(self) -> bool:
        """Bleeding or instability is transfused on physiology, not
        on a haemoglobin number that lags behind the loss."""
        return self in (TransfusionException.ACTIVE_BLEEDING,
                        TransfusionException.HAEMODYNAMIC_INSTABILITY)


@dataclass(frozen=True)
class TransfusionEpisode(Noted):
    """Red cells given to one screened patient in one episode."""

    episode_id: str
    screening_id: str
    transfused_on: date
    pre_transfusion_hb_g_dl: Fraction
    units_given: int
    reassessed_between_units: bool
    exception: TransfusionException
    recorded_by: str
    post_transfusion_hb_g_dl: Fraction | None = None


def validate_episode(episode: TransfusionEpisode, screening: PreopScreening, *,
                     today: date) -> TransfusionEpisode:
    require_plausible_hb(episode.pre_transfusion_hb_g_dl)
    if episode.post_transfusion_hb_g_dl is not None:
        require_plausible_hb(episode.post_transfusion_hb_g_dl)
    require_int_range(episode.units_given, "units_given", minimum=1, maximum=20)
    if episode.transfused_on > today:
        reject(f"transfused_on {episode.transfused_on.isoformat()} is in the future",
               "future_transfused_on")
    if episode.transfused_on < screening.screened_on:
        reject("transfused_on is before the screening it belongs to",
               "episode_before_screening")
    return normalised_record(episode, "episode_id", "screening_id")


# Restrictive threshold policy: transfuse below 7 g/dL, or below
# 8 g/dL after cardiac surgery or with cardiac ischaemia or
# symptomatic anaemia. The line itself does not trigger: at exactly
# the threshold the policy answer is reassess, not transfuse.
RESTRICTIVE_THRESHOLD_G_DL = Fraction(7)
CARDIAC_THRESHOLD_G_DL = Fraction(8)


@dataclass(frozen=True)
class EpisodeEvaluation(Reasoned):
    threshold_g_dl: Fraction
    threshold_compliant: bool
    single_unit_compliant: bool

    @property
    def compliant(self) -> bool:
        return self.threshold_compliant and self.single_unit_compliant


def restrictive_threshold(procedure: ProcedureCategory,
                          exception: TransfusionException) -> Fraction:
    if (procedure is ProcedureCategory.CARDIAC
            or exception in (TransfusionException.CARDIAC_ISCHAEMIA,
                             TransfusionException.SYMPTOMATIC_ANAEMIA)):
        return CARDIAC_THRESHOLD_G_DL
    return RESTRICTIVE_THRESHOLD_G_DL


def evaluate_episode(episode: TransfusionEpisode,
                     procedure: ProcedureCategory) -> EpisodeEvaluation:
    """Restrictive-threshold and single-unit policy for one episode.

    Single-unit policy: one unit, then reassess haemoglobin and
    symptoms before another. Multiple units comply only with that
    reassessment recorded, or under a bleeding/instability
    exception where waiting to reassess would itself be unsafe.
    """
    threshold = restrictive_threshold(procedure, episode.exception)
    bypass = episode.exception.bypasses_threshold
    threshold_ok = bypass or episode.pre_transfusion_hb_g_dl < threshold
    reasons = [f"exception:{episode.exception.value}" if bypass else
               "below_restrictive_threshold" if threshold_ok
               else "above_restrictive_threshold"]
    if episode.units_given == 1:
        single_ok, reason = True, "single_unit"
    elif episode.reassessed_between_units:
        single_ok, reason = True, "reassessed_between_units"
    elif bypass:
        single_ok, reason = True, "multiple_units_under_exception"
    else:
        single_ok, reason = False, "multiple_units_without_reassessment"
    reasons.append(reason)
    return EpisodeEvaluation(threshold, threshold_ok, single_ok,
                             reason_codes=tuple(reasons))

__all__ = [
    "CARDIAC_THRESHOLD_G_DL", "IRON_DEFICIENT_FERRITIN_BELOW", "IV_IRON_HB_BELOW",
    "MAX_PLAUSIBLE_HB_G_DL", "MIN_PLAUSIBLE_HB_G_DL", "ORAL_IRON_MIN_DAYS",
    "RESTRICTIVE_THRESHOLD_G_DL", "AnaemiaSeverity", "AnaemiaThresholds",
    "CellSalvageRecord", "EpisodeEvaluation", "IronAction", "IronTherapyRecommendation",
    "PbmPlan", "PreopScreening", "ProcedureCategory", "TransfusionEpisode",
    "TransfusionException", "TxaAssessment", "TxaContraindication", "TxaDecision",
    "anaemia_threshold", "assess_txa", "classify_anaemia", "evaluate_episode", "parse_hb",
    "recommend_iron", "require_plausible_hb", "restrictive_threshold", "validate_episode",
    "validate_plan", "validate_salvage", "validate_screening",
]
