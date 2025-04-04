"""Therapeutic apheresis patients, prescriptions, and courses.

The patient is an opaque reference with a diagnosis category, an exact
weight in grams, and a haematocrit as an exact fraction -- never a
name. Volumes follow the standard bedside arithmetic, kept exact:
total blood volume is 70 ml/kg, plasma volume is the non-cellular
share of it, and red-cell volume the cellular share. A plasma
exchange removes a stated multiple of the plasma volume; a red-cell
exchange is prescribed by the fraction of patient cells remaining,
which under continuous well-mixed exchange is exponential, so that
one volume is a 28-digit ``Decimal`` logarithm of exact inputs,
rounded up to the whole millilitre. Depletion and photopheresis
process a stated multiple of the total blood volume.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction

from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text

BLOOD_VOLUME_ML_PER_KG = 70
MIN_WEIGHT_GRAMS, MAX_WEIGHT_GRAMS = 5_000, 300_000
MIN_HAEMATOCRIT, MAX_HAEMATOCRIT = Fraction(1, 10), Fraction(7, 10)
MAX_PROCESSED_ML = 20_000
# Replacement presentations the service stocks: a 500 ml albumin
# bottle, a 250 ml plasma unit, and the red-cell content of one
# donor unit. Requirements are whole presentations, rounded up.
ALBUMIN_BOTTLE_ML, PLASMA_UNIT_ML, RED_CELL_UNIT_RBC_ML = 500, 250, 180


class DiagnosisCategory(ParseableEnum):
    NEUROLOGICAL = "neurological"
    HAEMATOLOGICAL = "haematological"
    RENAL = "renal"
    RHEUMATOLOGICAL = "rheumatological"
    TRANSPLANT = "transplant"
    METABOLIC = "metabolic"
    OTHER = "other"


class TherapeuticProcedure(ParseableEnum):
    PLASMA_EXCHANGE = "plasma_exchange"
    RED_CELL_EXCHANGE = "red_cell_exchange"
    PLATELET_DEPLETION = "platelet_depletion"
    LEUKODEPLETION = "leukodepletion"
    PHOTOPHERESIS = "photopheresis"

    @property
    def volume_basis(self) -> str:
        """What a session's recorded volume measures for this procedure."""
        return _VOLUME_BASES[self]


_VOLUME_BASES = {
    TherapeuticProcedure.PLASMA_EXCHANGE: "plasma removed",
    TherapeuticProcedure.RED_CELL_EXCHANGE: "donor red cells exchanged",
    TherapeuticProcedure.PLATELET_DEPLETION: "whole blood processed",
    TherapeuticProcedure.LEUKODEPLETION: "whole blood processed",
    TherapeuticProcedure.PHOTOPHERESIS: "whole blood processed",
}

# Default processed multiples of total blood volume where the
# prescription is stated that way; always overridable per course.
_DEFAULT_BLOOD_VOLUMES = {
    TherapeuticProcedure.PLATELET_DEPLETION: Fraction(3, 2),
    TherapeuticProcedure.LEUKODEPLETION: Fraction(2),
    TherapeuticProcedure.PHOTOPHERESIS: Fraction(3, 2),
}


class ReplacementKind(ParseableEnum):
    ALBUMIN = "albumin"
    PLASMA = "plasma"
    RED_CELLS = "red_cells"
    NONE = "none"

    @property
    def unit_ml(self) -> int | None:
        return _REPLACEMENT_UNIT_ML[self]


_REPLACEMENT_UNIT_ML: dict[ReplacementKind, int | None] = {
    ReplacementKind.ALBUMIN: ALBUMIN_BOTTLE_ML, ReplacementKind.PLASMA: PLASMA_UNIT_ML,
    ReplacementKind.RED_CELLS: RED_CELL_UNIT_RBC_ML, ReplacementKind.NONE: None,
}

_ALLOWED_REPLACEMENT = {
    TherapeuticProcedure.PLASMA_EXCHANGE: frozenset(
        {ReplacementKind.ALBUMIN, ReplacementKind.PLASMA}),
    TherapeuticProcedure.RED_CELL_EXCHANGE: frozenset({ReplacementKind.RED_CELLS}),
    TherapeuticProcedure.PLATELET_DEPLETION: frozenset({ReplacementKind.NONE}),
    TherapeuticProcedure.LEUKODEPLETION: frozenset({ReplacementKind.NONE}),
    TherapeuticProcedure.PHOTOPHERESIS: frozenset({ReplacementKind.NONE}),
}


def default_replacement(procedure: TherapeuticProcedure) -> ReplacementKind:
    """Usual replacement: albumin for plasma exchange, donor red cells
    for red-cell exchange, and none counted for depletion work."""
    return {TherapeuticProcedure.PLASMA_EXCHANGE: ReplacementKind.ALBUMIN,
            TherapeuticProcedure.RED_CELL_EXCHANGE: ReplacementKind.RED_CELLS}.get(
                procedure, ReplacementKind.NONE)


def parse_weight_kg(text: str) -> int:
    """Exact kilograms to whole grams within the therapeutic range."""
    try:
        kilograms = Decimal(text.strip())
    except InvalidOperation:
        reject(f"weight {text!r} is not a number of kilograms", "bad_weight")
    grams = kilograms * 1000
    if not kilograms.is_finite() or grams != grams.to_integral_value():
        reject(f"weight {text!r}kg is not a whole number of grams", "bad_weight")
    return require_int_range(int(grams), "weight_grams", minimum=MIN_WEIGHT_GRAMS,
                             maximum=MAX_WEIGHT_GRAMS,
                             message=f"weight {text}kg outside therapeutic range")


def parse_haematocrit(text: str) -> Fraction:
    """Haematocrit as an exact fraction, spelled ``0.42`` by operators."""
    try:
        value = Fraction(Decimal(text.strip()))
    except (InvalidOperation, ValueError):
        reject(f"haematocrit {text!r} is not a decimal fraction", "bad_haematocrit")
    return validate_haematocrit(value)


def parse_fraction(text: str, field: str) -> Fraction:
    """An exact prescription multiple, spelled ``1.5`` or ``3/2``."""
    try:
        return Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"{field} {text!r} is not a number or fraction", f"bad_{field}")


def validate_haematocrit(value: Fraction) -> Fraction:
    if not MIN_HAEMATOCRIT <= value <= MAX_HAEMATOCRIT:
        reject(f"haematocrit {float(value):.3f} outside "
               f"{float(MIN_HAEMATOCRIT)}..{float(MAX_HAEMATOCRIT)}", "haematocrit_out_of_range")
    return value


@dataclass(frozen=True)
class TherapeuticPatient:
    patient_ref: str
    diagnosis: DiagnosisCategory
    weight_grams: int
    haematocrit: Fraction
    registered_at: datetime
    registered_by: str
    notes: str = ""

    @property
    def total_blood_volume_ml(self) -> Fraction:
        return Fraction(self.weight_grams * BLOOD_VOLUME_ML_PER_KG, 1000)

    @property
    def plasma_volume_ml(self) -> Fraction:
        return self.total_blood_volume_ml * (1 - self.haematocrit)

    @property
    def red_cell_volume_ml(self) -> Fraction:
        return self.total_blood_volume_ml * self.haematocrit


def validate_patient(patient: TherapeuticPatient) -> TherapeuticPatient:
    require_aware(patient.registered_at)
    require_int_range(patient.weight_grams, "weight_grams", minimum=MIN_WEIGHT_GRAMS,
                      maximum=MAX_WEIGHT_GRAMS,
                      message=f"weight {patient.weight_grams}g outside therapeutic range")
    validate_haematocrit(patient.haematocrit)
    return replace(patient, patient_ref=require_identifier(patient.patient_ref, "patient_ref"),
                   registered_by=require_text(patient.registered_by, "registered_by"),
                   notes=patient.notes.strip())

