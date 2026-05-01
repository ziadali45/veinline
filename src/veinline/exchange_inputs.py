"""Exchange inputs: limits, parsing, and red-cell physiology.

The measured inputs a plan is built from, the ranges they must lie
in, the exact parsing of haematocrit/HbS/antigen spellings, and
the identities relating them: Nadler blood volume, the fraction
of patient cells remaining, and projected post-exchange HbS.
Every derived volume is an exact ``Fraction``. The record
identifier mixins shared by plan, session, and candidate unit
live here too, so the field spelling cannot drift between them.
Plans and candidate units live in ``veinline.exchange``, sessions
in ``veinline.exchange_sessions``; all are re-exported from the
former.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.orders import normalise_antigens
from veinline.phenotypes import ANTIGEN_ORDER
from veinline.validation import ParseableEnum, parse_weight_grams, require_int_range

MIN_HEIGHT_CM, MAX_HEIGHT_CM = 120, 220
MIN_WEIGHT_GRAMS, MAX_WEIGHT_GRAMS = 30_000, 200_000
MIN_INITIAL_HAEMATOCRIT, MAX_INITIAL_HAEMATOCRIT = Fraction(3, 20), Fraction(2, 5)
MIN_TARGET_HAEMATOCRIT, MAX_TARGET_HAEMATOCRIT = Fraction(1, 5), Fraction(33, 100)
MAX_HAEMATOCRIT_RISE = Fraction(1, 10)
MIN_INITIAL_HBS, MIN_TARGET_HBS, MAX_TARGET_HBS = Fraction(3, 10), Fraction(1, 20), Fraction(1, 2)
MIN_UNIT_VOLUME_ML, MAX_UNIT_VOLUME_ML = 220, 320
UNIT_HAEMATOCRIT_RANGE = (Fraction(1, 2), Fraction(7, 10))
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


def fraction_range(value: Fraction, field: str, low: Fraction, high: Fraction) -> Fraction:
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
    # Wide enough for donor-unit haematocrit; plan/session validation
    # narrows patient and post-exchange values to their own ranges.
    return fraction_range(_parse_decimal(text, field), field,
                           Fraction(1, 10), Fraction(7, 10))


def parse_hbs_percent(text: str, field: str) -> Fraction:
    """HbS spelled as a percent (``85`` or ``82.5``) to an exact share."""
    return fraction_range(_parse_decimal(text, field) / 100, field,
                           Fraction(1, 100), Fraction(1))


def ordered_antigens(names: Collection[str]) -> tuple[str, ...]:
    """Antigen names in clinical reporting order, duplicates dropped."""
    return tuple(name for name in ANTIGEN_ORDER if name in names)


def parse_antigen_list(text: str | None) -> tuple[str, ...]:
    """Comma-separated antigen names, in clinical reporting order."""
    if not text:
        return ()
    return ordered_antigens(normalise_antigens(tuple(text.split(","))))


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


# Identifier and trailing fields shared by the records below, defined
# once so the field spelling cannot drift between plan and session.
@dataclass(frozen=True)
class PlanRef:
    plan_id: str


@dataclass(frozen=True)
class PatientRef:
    patient_ref: str


@dataclass(frozen=True)
class SessionRef:
    session_id: str


@dataclass(frozen=True)
class UnitRef:
    unit_id: str
