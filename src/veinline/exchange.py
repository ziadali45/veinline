"""Red-cell exchange planning for sickle-cell patients.

A plan answers, before a machine is booked, how much donor red-cell
volume must replace how much of the patient's own cells to bring
haemoglobin S (HbS) down to target without raising haematocrit into
hyperviscosity. Patient blood volume is Nadler's height/weight/sex
formula, not a flat ml/kg rule, and every derived volume is an exact
``Fraction``: the fraction of patient cells remaining (FCR) follows
from the HbS and haematocrit targets, donor red cells retained are
the target red-cell volume less the patient cells left, and the
projected post-exchange HbS is that identity read backwards.

The plan is a net-replacement calculation. A continuous-exchange
machine also removes some donor cells it has just infused, so the
whole-blood volume it processes is recorded on the session and the
session is judged on measured post-exchange HbS and haematocrit,
never on processed volume alone. Iron is accounted on the same net
basis: exchange removes iron with the patient's cells, which is why
a haematocrit-neutral exchange is iron-neutral where a top-up
transfusion of the same donor volume is not.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from veinline.blood import BloodGroup
from veinline.donors import Sex
from veinline.failures import reject
from veinline.orders import normalise_antigens
from veinline.phenotypes import ANTIGEN_ORDER
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    parse_weight_grams,
    require_identifier,
    require_int_range,
    require_text,
)

MIN_HEIGHT_CM, MAX_HEIGHT_CM = 120, 220
MIN_WEIGHT_GRAMS, MAX_WEIGHT_GRAMS = 30_000, 200_000
MIN_INITIAL_HAEMATOCRIT, MAX_INITIAL_HAEMATOCRIT = Fraction(3, 20), Fraction(2, 5)
MIN_TARGET_HAEMATOCRIT, MAX_TARGET_HAEMATOCRIT = Fraction(1, 5), Fraction(33, 100)
MAX_HAEMATOCRIT_RISE = Fraction(1, 10)
MIN_INITIAL_HBS, MIN_TARGET_HBS, MAX_TARGET_HBS = Fraction(3, 10), Fraction(1, 20), Fraction(1, 2)
MIN_UNIT_VOLUME_ML, MAX_UNIT_VOLUME_ML = 220, 320
MIN_UNIT_HAEMATOCRIT, MAX_UNIT_HAEMATOCRIT = Fraction(1, 2), Fraction(7, 10)
MAX_UNITS, MAX_UNIT_AGE_DAYS = 24, 35
# Red cells carry about 340 g/l haemoglobin and haemoglobin 3.47 mg
# iron per gram, so one millilitre of red cells holds ~1.18 mg iron.
IRON_MG_PER_ML_RBC = Fraction(59, 50)
# Post-exchange haematocrit may land this far either side of target
# before the session counts as missing its haematocrit aim.
HAEMATOCRIT_BAND = Fraction(1, 50)

# Nadler coefficients (litres): a*height(m)^3 + b*weight(kg) + c.
_NADLER = {Sex.MALE: (Fraction(3669, 10000), Fraction(3219, 100000), Fraction(6041, 10000)),
           Sex.FEMALE: (Fraction(3561, 10000), Fraction(3308, 100000), Fraction(1833, 10000))}


class ExchangeIndication(ParseableEnum):
    ACUTE_CHEST = "acute_chest"
    STROKE = "stroke"
    PRE_OPERATIVE = "pre_operative"
    CHRONIC_PROGRAMME = "chronic_programme"
    PRIAPISM = "priapism"
    MULTIORGAN_FAILURE = "multiorgan_failure"
    OTHER = "other"


class MatchLevel(ParseableEnum):
    """Prophylactic phenotype matching every donor unit must meet."""

    RH_KELL = "rh_kell"
    EXTENDED = "extended"

    @property
    def antigens(self) -> tuple[str, ...]:
        return _MATCH_ANTIGENS[self]


_MATCH_ANTIGENS = {
    MatchLevel.RH_KELL: ("C", "c", "E", "e", "K"),
    MatchLevel.EXTENDED: ("C", "c", "E", "e", "K", "Fya", "Fyb", "Jka", "Jkb", "S", "s"),
}


def _fraction_range(value: Fraction, field: str, low: Fraction, high: Fraction) -> Fraction:
    if not low <= value <= high:
        reject(f"{field} {value} outside {low}..{high}", f"{field}_out_of_range")
    return value


def _parse_decimal(text: str, field: str) -> Fraction:
    try:
        return Fraction(Decimal(text.strip()))
    except (InvalidOperation, ValueError):
        reject(f"{field} {text!r} is not a decimal number", f"bad_{field}")


def parse_exchange_weight_kg(text: str) -> int:
    """Exact kilograms to whole grams within the exchange range."""
    return parse_weight_grams(text, minimum=MIN_WEIGHT_GRAMS, maximum=MAX_WEIGHT_GRAMS,
                              outside="exchange range")


def parse_haematocrit(text: str, field: str) -> Fraction:
    return _fraction_range(_parse_decimal(text, field), field,
                           Fraction(1, 10), Fraction(1, 2))


def parse_hbs_percent(text: str, field: str) -> Fraction:
    """HbS spelled as a percent (``85`` or ``82.5``) to an exact share."""
    return _fraction_range(_parse_decimal(text, field) / 100, field,
                           Fraction(1, 100), Fraction(1))


def parse_antibody_antigens(text: str | None) -> tuple[str, ...]:
    """Comma-separated antibody antigens, in clinical reporting order."""
    if not text:
        return ()
    known = normalise_antigens(tuple(text.split(",")))
    return tuple(name for name in ANTIGEN_ORDER if name in known)


def nadler_blood_volume_ml(sex: Sex, height_cm: int, weight_grams: int) -> Fraction:
    """Patient blood volume by Nadler, exact to the fraction of a ml."""
    if sex not in _NADLER:
        reject("Nadler blood volume needs sex male or female", "nadler_sex_required")
    require_int_range(height_cm, "height_cm", minimum=MIN_HEIGHT_CM, maximum=MAX_HEIGHT_CM,
                      message=f"height {height_cm}cm outside exchange range")
    require_int_range(weight_grams, "weight_grams", minimum=MIN_WEIGHT_GRAMS,
                      maximum=MAX_WEIGHT_GRAMS,
                      message=f"weight {weight_grams}g outside exchange range")
    cubic, per_kg, constant = _NADLER[sex]
    height_m = Fraction(height_cm, 100)
    litres = cubic * height_m ** 3 + per_kg * Fraction(weight_grams, 1000) + constant
    return litres * 1000


def fraction_remaining(initial_hbs: Fraction, target_hbs: Fraction,
                       initial_haematocrit: Fraction,
                       target_haematocrit: Fraction) -> Fraction:
    """Share of the patient's own red cells that may remain.

    Post-exchange HbS is the remaining patient haemoglobin over all
    haemoglobin present; at equal mean cell haemoglobin that is
    ``initial_hbs * FCR * initial_haematocrit / target_haematocrit``,
    so the FCR meeting the HbS target is that identity solved for it.
    Raising haematocrit dilutes HbS, so it allows a higher FCR.
    """
    remaining = target_hbs / initial_hbs * target_haematocrit / initial_haematocrit
    if remaining >= 1:
        reject(f"targets leave fraction remaining {remaining}, no exchange needed",
               "fraction_remaining_not_below_one")
    return remaining


def projected_hbs(initial_hbs: Fraction, remaining: Fraction,
                  initial_haematocrit: Fraction, post_haematocrit: Fraction) -> Fraction:
    """Exact post-exchange HbS share for a given fraction remaining."""
    return initial_hbs * remaining * initial_haematocrit / post_haematocrit


@dataclass(frozen=True)
class DonorUnitRequirement:
    """What every unit for one plan must be, besides ABO/Rh suitable."""

    units: int
    sickle_negative: bool
    leucodepleted: bool
    match_level: MatchLevel
    phenotype_match_antigens: tuple[str, ...]
    antibody_negative_antigens: tuple[str, ...]
    max_unit_age_days: int


@dataclass(frozen=True)
class ExchangePlan:
    """One planned exchange; derived volumes frozen beside the inputs.

    Freezing the exact fractions means a later coefficient or policy
    change never rewrites what a past plan prescribed, and
    ``validate_plan`` can prove the stored arithmetic still agrees
    with the inputs it was derived from.
    """

    plan_id: str
    patient_ref: str
    indication: ExchangeIndication
    sex: Sex
    height_cm: int
    weight_grams: int
    blood_group: BloodGroup
    initial_haematocrit: Fraction
    target_haematocrit: Fraction
    initial_hbs: Fraction
    target_hbs: Fraction
    fraction_remaining: Fraction
    total_blood_volume_ml: Fraction
    initial_rbc_ml: Fraction
    target_rbc_ml: Fraction
    donor_rbc_ml: Fraction
    donor_unit_volume_ml: int
    donor_unit_haematocrit: Fraction
    units_required: int
    match_level: MatchLevel
    antibody_antigens: tuple[str, ...]
    sickle_negative: bool
    max_unit_age_days: int
    planned_on: date
    created_at: datetime
    created_by: str
    notes: str = ""

    @property
    def patient_rbc_removed_ml(self) -> Fraction:
        return self.initial_rbc_ml * (1 - self.fraction_remaining)

    @property
    def whole_blood_removed_ml(self) -> Fraction:
        """Patient whole blood carrying the removed red cells."""
        return self.total_blood_volume_ml * (1 - self.fraction_remaining)

    @property
    def donor_volume_ml(self) -> Fraction:
        """Donor unit volume (cells plus additive) to infuse, net."""
        return self.donor_rbc_ml / self.donor_unit_haematocrit

    @property
    def unit_rbc_ml(self) -> Fraction:
        return self.donor_unit_volume_ml * self.donor_unit_haematocrit

    @property
    def supplied_rbc_ml(self) -> Fraction:
        return self.units_required * self.unit_rbc_ml

    @property
    def surplus_rbc_ml(self) -> Fraction:
        return self.supplied_rbc_ml - self.donor_rbc_ml

    @property
    def projected_hbs(self) -> Fraction:
        return projected_hbs(self.initial_hbs, self.fraction_remaining,
                             self.initial_haematocrit, self.target_haematocrit)

    @property
    def iron_removed_mg(self) -> Fraction:
        return self.patient_rbc_removed_ml * IRON_MG_PER_ML_RBC

    @property
    def iron_infused_mg(self) -> Fraction:
        return self.donor_rbc_ml * IRON_MG_PER_ML_RBC

    @property
    def net_iron_mg(self) -> Fraction:
        """Iron gained; zero when target haematocrit equals initial."""
        return self.iron_infused_mg - self.iron_removed_mg

    @property
    def requirement(self) -> DonorUnitRequirement:
        return DonorUnitRequirement(
            self.units_required, True, True, self.match_level,
            self.match_level.antigens, self.antibody_antigens, self.max_unit_age_days)


def _check_targets(plan: ExchangePlan) -> None:
    _fraction_range(plan.initial_haematocrit, "initial_haematocrit",
                    MIN_INITIAL_HAEMATOCRIT, MAX_INITIAL_HAEMATOCRIT)
    if plan.target_haematocrit > MAX_TARGET_HAEMATOCRIT:
        reject(f"target haematocrit {plan.target_haematocrit} risks hyperviscosity; "
               f"ceiling is {MAX_TARGET_HAEMATOCRIT}", "target_haematocrit_too_high")
    _fraction_range(plan.target_haematocrit, "target_haematocrit",
                    MIN_TARGET_HAEMATOCRIT, MAX_TARGET_HAEMATOCRIT)
    if plan.target_haematocrit - plan.initial_haematocrit > MAX_HAEMATOCRIT_RISE:
        reject("target haematocrit rises more than 0.10 above initial",
               "haematocrit_rise_too_large")
    _fraction_range(plan.initial_hbs, "initial_hbs", MIN_INITIAL_HBS, Fraction(1))
    _fraction_range(plan.target_hbs, "target_hbs", MIN_TARGET_HBS, MAX_TARGET_HBS)
    if plan.target_hbs >= plan.initial_hbs:
        reject("target HbS must be below initial HbS", "target_hbs_not_below_initial")
    _fraction_range(plan.donor_unit_haematocrit, "donor_unit_haematocrit",
                    MIN_UNIT_HAEMATOCRIT, MAX_UNIT_HAEMATOCRIT)
    require_int_range(plan.donor_unit_volume_ml, "donor_unit_volume_ml",
                      minimum=MIN_UNIT_VOLUME_ML, maximum=MAX_UNIT_VOLUME_ML,
                      message=f"donor unit {plan.donor_unit_volume_ml}ml outside range")
    require_int_range(plan.max_unit_age_days, "max_unit_age_days", minimum=1,
                      maximum=MAX_UNIT_AGE_DAYS,
                      message=f"unit age limit {plan.max_unit_age_days}d outside range")
    if not plan.sickle_negative:
        reject("exchange units must be sickle-negative", "sickle_negative_required")
    normalise_antigens(plan.antibody_antigens)


def _derived(plan: ExchangePlan) -> tuple[Fraction, Fraction, Fraction, Fraction, Fraction, int]:
    remaining = fraction_remaining(plan.initial_hbs, plan.target_hbs,
                                   plan.initial_haematocrit, plan.target_haematocrit)
    blood_volume = nadler_blood_volume_ml(plan.sex, plan.height_cm, plan.weight_grams)
    initial_rbc = blood_volume * plan.initial_haematocrit
    target_rbc = blood_volume * plan.target_haematocrit
    donor_rbc = target_rbc - remaining * initial_rbc
    unit_rbc = plan.donor_unit_volume_ml * plan.donor_unit_haematocrit
    units = -(-donor_rbc // unit_rbc)
    if units > MAX_UNITS:
        reject(f"plan needs {units} units, above the {MAX_UNITS} sanity ceiling",
               "units_required_implausible")
    return remaining, blood_volume, initial_rbc, target_rbc, donor_rbc, int(units)


def validate_plan(plan: ExchangePlan) -> ExchangePlan:
    """Normalise a plan, proving its frozen arithmetic from its inputs."""
    require_aware(plan.created_at)
    _check_targets(plan)
    checked = replace(plan, plan_id=require_identifier(plan.plan_id, "plan_id"),
                      patient_ref=require_identifier(plan.patient_ref, "patient_ref"),
                      created_by=require_text(plan.created_by, "created_by"),
                      antibody_antigens=tuple(name for name in ANTIGEN_ORDER
                                              if name in plan.antibody_antigens),
                      notes=plan.notes.strip())
    expected = _derived(checked)
    stored = (checked.fraction_remaining, checked.total_blood_volume_ml,
              checked.initial_rbc_ml, checked.target_rbc_ml, checked.donor_rbc_ml,
              checked.units_required)
    if stored != expected:
        reject(f"plan {checked.plan_id} derived volumes disagree with its inputs",
               "plan_arithmetic_mismatch")
    return checked


def build_plan(plan_id: str, patient_ref: str, *, indication: ExchangeIndication, sex: Sex,
               height_cm: int, weight_grams: int, blood_group: BloodGroup,
               initial_haematocrit: Fraction, target_haematocrit: Fraction,
               initial_hbs: Fraction, target_hbs: Fraction, planned_on: date,
               created_at: datetime, created_by: str,
               donor_unit_volume_ml: int = 280,
               donor_unit_haematocrit: Fraction = Fraction(3, 5),
               match_level: MatchLevel = MatchLevel.RH_KELL,
               antibody_antigens: tuple[str, ...] = (),
               max_unit_age_days: int = 10, notes: str = "") -> ExchangePlan:
    """Plan one exchange from measured inputs; see module docstring."""
    draft = ExchangePlan(plan_id, patient_ref, indication, sex, height_cm, weight_grams,
                         blood_group, initial_haematocrit, target_haematocrit, initial_hbs,
                         target_hbs, Fraction(0), Fraction(0), Fraction(0), Fraction(0),
                         Fraction(0), donor_unit_volume_ml, donor_unit_haematocrit, 0,
                         match_level, antibody_antigens, True, max_unit_age_days,
                         planned_on, created_at, created_by, notes)
    _check_targets(draft)
    remaining, blood_volume, initial_rbc, target_rbc, donor_rbc, units = _derived(draft)
    return validate_plan(replace(draft, fraction_remaining=remaining,
                                 total_blood_volume_ml=blood_volume,
                                 initial_rbc_ml=initial_rbc, target_rbc_ml=target_rbc,
                                 donor_rbc_ml=donor_rbc, units_required=units))
