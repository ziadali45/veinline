"""Ferritin classification, results, and supplement advice.

Split from veinline.ferritin, which keeps interval, deferral, and
trend recommendations and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.records import Noted, RecordedBy
from veinline.validation import (
    ParseableEnum,
    require_identifier,
    require_int_range,
    require_text,
)

# Outside this band a ferritin reading is a data-entry error (wrong
# unit, misplaced decimal), not a donor result, so it is refused
# rather than classified. The floor is exclusive: zero is no assay.
MAX_PLAUSIBLE_FERRITIN_NG_ML = Fraction(2000)


class IronStatus(ParseableEnum):
    DEFICIENT = "deficient"
    BORDERLINE = "borderline"
    ADEQUATE = "adequate"
    HIGH = "high"

    @property
    def at_risk(self) -> bool:
        """Deficient and borderline donors need action, not routine recall."""
        return self in (IronStatus.DEFICIENT, IronStatus.BORDERLINE)


@dataclass(frozen=True)
class IronThresholds:
    """Boundary lines for one sex; see the module table."""

    deficient_below: Fraction
    adequate_from: Fraction
    high_above: Fraction


_THRESHOLDS: dict[Sex, IronThresholds] = {
    Sex.FEMALE: IronThresholds(Fraction(15), Fraction(30), Fraction(150)),
    Sex.MALE: IronThresholds(Fraction(15), Fraction(50), Fraction(300)),
    Sex.UNSPECIFIED: IronThresholds(Fraction(15), Fraction(50), Fraction(150)),
}


def thresholds_for(sex: Sex) -> IronThresholds:
    return _THRESHOLDS[sex]


def classify_iron(ferritin_ng_ml: Fraction, sex: Sex) -> IronStatus:
    """Classify one exact ferritin value against ``sex`` thresholds."""
    lines = thresholds_for(sex)
    if ferritin_ng_ml < lines.deficient_below:
        return IronStatus.DEFICIENT
    if ferritin_ng_ml < lines.adequate_from:
        return IronStatus.BORDERLINE
    if ferritin_ng_ml > lines.high_above:
        return IronStatus.HIGH
    return IronStatus.ADEQUATE


def parse_ferritin(text: str) -> Fraction:
    """Parse an exact ng/mL value such as ``12.5``; floats never enter."""
    try:
        value = Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"ferritin {text!r} is not a number of ng/mL", "bad_ferritin")
    return require_plausible_ferritin(value)


def require_plausible_ferritin(value: Fraction) -> Fraction:
    if not isinstance(value, Fraction):
        reject("ferritin must be an exact Fraction of ng/mL", "ferritin_not_exact")
    if not Fraction(0) < value <= MAX_PLAUSIBLE_FERRITIN_NG_ML:
        reject(f"ferritin {value} ng/mL is outside the recordable range",
               "implausible_ferritin")
    return value


@dataclass(frozen=True)
class FerritinResult(Noted, RecordedBy):
    """One assayed ferritin result for one donor on one date."""

    result_id: str
    donor_id: str
    ferritin_ng_ml: Fraction
    assayed_on: date
    assay: str

    def status(self, sex: Sex) -> IronStatus:
        return classify_iron(self.ferritin_ng_ml, sex)


def validate_result(result: FerritinResult, *, today: date) -> FerritinResult:
    """Return a normalised result, refusing implausible captures."""
    require_plausible_ferritin(result.ferritin_ng_ml)
    if result.assayed_on > today:
        reject(f"assayed_on {result.assayed_on.isoformat()} is in the future",
               "future_assayed_on")
    return replace(result, result_id=require_identifier(result.result_id, "result_id"),
                   donor_id=require_identifier(result.donor_id, "donor_id"),
                   assay=require_text(result.assay, "assay"),
                   recorded_by=require_text(result.recorded_by, "actor"),
                   notes=result.notes.strip())


class SupplementPreparation(ParseableEnum):
    FERROUS_SULFATE = "ferrous_sulfate"
    FERROUS_FUMARATE = "ferrous_fumarate"
    FERROUS_GLUCONATE = "ferrous_gluconate"
    DIETARY_ONLY = "dietary_only"
    NONE = "none"

    @property
    def is_iron_salt(self) -> bool:
        return self not in (SupplementPreparation.DIETARY_ONLY, SupplementPreparation.NONE)


@dataclass(frozen=True)
class IronSupplementAdvice(Noted):
    """Supplementation advice for one donor; dose is elemental iron
    per dose (not salt weight), alternate-day is doses_per_week < 7."""

    advice_id: str
    donor_id: str
    advised_on: date
    preparation: SupplementPreparation
    elemental_iron_mg: int
    doses_per_week: int
    duration_days: int
    advised_by: str
    based_on_result_id: str | None = None

    @property
    def ends_on(self) -> date | None:
        if not self.duration_days:
            return None
        return self.advised_on + timedelta(days=self.duration_days - 1)


def validate_advice(advice: IronSupplementAdvice, *, today: date) -> IronSupplementAdvice:
    """Return normalised advice, refusing incoherent regimens."""
    if advice.advised_on > today:
        reject(f"advised_on {advice.advised_on.isoformat()} is in the future",
               "future_advised_on")
    if advice.preparation.is_iron_salt:
        require_int_range(advice.elemental_iron_mg, "elemental_iron_mg", minimum=10,
                          maximum=200)
        require_int_range(advice.doses_per_week, "doses_per_week", minimum=1, maximum=14)
        require_int_range(advice.duration_days, "duration_days", minimum=7, maximum=180)
    elif advice.elemental_iron_mg or advice.doses_per_week:
        reject(f"{advice.preparation.value} advice carries no iron dose",
               "dose_without_preparation")
    elif advice.preparation is SupplementPreparation.DIETARY_ONLY:
        require_int_range(advice.duration_days, "duration_days", minimum=7, maximum=365)
    elif advice.duration_days:
        reject("no-supplement advice has no duration", "duration_without_advice")
    based_on = advice.based_on_result_id
    return replace(advice, advice_id=require_identifier(advice.advice_id, "advice_id"),
                   donor_id=require_identifier(advice.donor_id, "donor_id"),
                   advised_by=require_text(advice.advised_by, "actor"),
                   based_on_result_id=(require_identifier(based_on, "based_on_result_id")
                                       if based_on else None),
                   notes=advice.notes.strip())


@dataclass(frozen=True)
class SupplementPlan:
    """The standing recommendation for one iron status."""

    preparation: SupplementPreparation
    elemental_iron_mg: int
    doses_per_week: int
    duration_days: int
    reason_code: str


_PLANS: dict[IronStatus, SupplementPlan] = {
    # 65 mg elemental iron: one standard ferrous sulfate tablet.
    IronStatus.DEFICIENT: SupplementPlan(
        SupplementPreparation.FERROUS_SULFATE, 65, 7, 90, "replace_deficient_stores"),
    IronStatus.BORDERLINE: SupplementPlan(
        SupplementPreparation.FERROUS_SULFATE, 65, 3, 60, "rebuild_borderline_stores"),
    IronStatus.ADEQUATE: SupplementPlan(
        SupplementPreparation.DIETARY_ONLY, 0, 0, 90, "maintain_through_diet"),
    IronStatus.HIGH: SupplementPlan(
        SupplementPreparation.NONE, 0, 0, 0, "investigate_high_ferritin"),
}


def supplement_plan(status: IronStatus) -> SupplementPlan:
    return _PLANS[status]

