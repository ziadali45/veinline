"""Iron and tranexamic-acid treatment decisions for a screening.

The standing iron plan follows severity, iron stores, and the time
left before surgery; tranexamic acid follows the procedure's
expected blood loss and the patient's contraindications. Both are
pure decisions over one ``PreopScreening`` -- recording the chosen
bundle is ``veinline.pbm``'s plan, not this module's.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction

from veinline.pbm_screening import AnaemiaSeverity, PreopScreening
from veinline.records import Reasoned
from veinline.validation import ParseableEnum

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
