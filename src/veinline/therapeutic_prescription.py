"""Therapeutic apheresis patients and exchange prescriptions.

Split from ``veinline.therapeutic`` (which keeps courses, sessions,
adverse events, and progress, and re-exports these names). Volumes
follow the standard bedside arithmetic, kept exact: total blood
volume is 70 ml/kg, plasma volume is the non-cellular share of it,
and red-cell volume the cellular share.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    parse_weight_grams,
    require_identifier,
    require_int_range,
    require_text,
)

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


def _require_replacement_allowed(procedure: TherapeuticProcedure, kind: ReplacementKind) -> None:
    if kind not in _ALLOWED_REPLACEMENT[procedure]:
        allowed = ", ".join(sorted(item.value for item in _ALLOWED_REPLACEMENT[procedure]))
        reject(f"{procedure.value} replacement is {allowed}, not {kind.value}",
               "replacement_not_applicable")


def default_replacement(procedure: TherapeuticProcedure) -> ReplacementKind:
    """Usual replacement: albumin for plasma exchange, donor red cells
    for red-cell exchange, and none counted for depletion work."""
    return {TherapeuticProcedure.PLASMA_EXCHANGE: ReplacementKind.ALBUMIN,
            TherapeuticProcedure.RED_CELL_EXCHANGE: ReplacementKind.RED_CELLS}.get(
                procedure, ReplacementKind.NONE)


# Identifier fields shared by the records below, defined once so the
# field spelling cannot drift between patient, course, and session.
@dataclass(frozen=True)
class _PatientRef:
    patient_ref: str


@dataclass(frozen=True)
class _CourseRef:
    course_id: str


@dataclass(frozen=True)
class _SessionRef:
    session_id: str


@dataclass(frozen=True)
class _EventRef:
    event_id: str


@dataclass(frozen=True)
class _ProcedureTyped:
    procedure: TherapeuticProcedure


# Keyword-only fields shared by records whose other fields differ;
# keyword-only keeps them out of the positional field order.


@dataclass(frozen=True, kw_only=True)
class _ReplacementTyped:
    replacement_kind: ReplacementKind


@dataclass(frozen=True, kw_only=True)
class _PlannedSessions:
    planned_sessions: int


def parse_weight_kg(text: str) -> int:
    """Exact kilograms to whole grams within the therapeutic range."""
    return parse_weight_grams(text, minimum=MIN_WEIGHT_GRAMS, maximum=MAX_WEIGHT_GRAMS,
                              outside="therapeutic range")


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
class TherapeuticPatient(_PatientRef, Noted):
    diagnosis: DiagnosisCategory
    weight_grams: int
    haematocrit: Fraction
    registered_at: datetime
    registered_by: str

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


@dataclass(frozen=True)
class Prescription(_ProcedureTyped):
    """One session's target volume on the procedure's own basis.

    ``exact_ml`` is the exact fraction where the arithmetic is
    rational; the red-cell exchange logarithm leaves it ``None`` and
    ``decimal_ml`` carries the 28-digit value instead. ``target_ml``
    is either rounded up, so a prescription never under-exchanges.
    """

    exact_ml: Fraction | None
    decimal_ml: Decimal
    target_ml: int
    fraction_remaining: Fraction | None = None


@contextmanager
def _exact_decimal() -> Iterator[None]:
    """28-digit decimal arithmetic for the one transcendental volume."""
    with localcontext() as context:
        context.prec = 28
        yield


def _decimal_of(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _prescription(procedure: TherapeuticProcedure, exact: Fraction) -> Prescription:
    target = -(-exact.numerator // exact.denominator)
    return Prescription(procedure, exact, _decimal_of(exact), target)


def _require_multiple(value: Fraction, field: str, low: Fraction, high: Fraction) -> Fraction:
    if not low <= value <= high:
        reject(f"{field} {value} outside {low}..{high}", f"{field}_out_of_range")
    return value


def prescribe(patient: TherapeuticPatient, procedure: TherapeuticProcedure, *,
              plasma_volumes: Fraction = Fraction(1),
              fraction_remaining: Fraction = Fraction(3, 10),
              blood_volumes: Fraction | None = None) -> Prescription:
    """Target volume for one session of ``procedure`` on ``patient``.

    Plasma exchange: ``plasma_volumes`` (1/2..2) of the plasma
    volume. Red-cell exchange: donor red-cell volume that leaves
    ``fraction_remaining`` (1/20..9/10) of the patient's cells, from
    ``-red_cell_volume * ln(fraction_remaining)``. Depletion and
    photopheresis: ``blood_volumes`` (1/2..3, procedure default) of
    the total blood volume processed.
    """
    validate_patient(patient)
    if procedure is TherapeuticProcedure.PLASMA_EXCHANGE:
        multiple = _require_multiple(plasma_volumes, "plasma_volumes", Fraction(1, 2), Fraction(2))
        return _prescription(procedure, patient.plasma_volume_ml * multiple)
    if procedure is TherapeuticProcedure.RED_CELL_EXCHANGE:
        remaining = _require_multiple(fraction_remaining, "fraction_remaining",
                                      Fraction(1, 20), Fraction(9, 10))
        with _exact_decimal():
            exact = -_decimal_of(patient.red_cell_volume_ml) * _decimal_of(remaining).ln()
            target = int(exact.to_integral_value(rounding="ROUND_CEILING"))
        return Prescription(procedure, None, exact, target, remaining)
    multiple = _require_multiple(blood_volumes or _DEFAULT_BLOOD_VOLUMES[procedure],
                                 "blood_volumes", Fraction(1, 2), Fraction(3))
    return _prescription(procedure, patient.total_blood_volume_ml * multiple)


def fraction_remaining_after(patient: TherapeuticPatient, rbc_exchanged_ml: int) -> Decimal:
    """Patient-cell fraction left after exchanging that much red-cell volume."""
    require_int_range(rbc_exchanged_ml, "rbc_exchanged_ml", minimum=0, maximum=MAX_PROCESSED_ML,
                      message=f"exchanged {rbc_exchanged_ml}ml outside 0..{MAX_PROCESSED_ML}")
    with _exact_decimal():
        ratio = Decimal(rbc_exchanged_ml) / _decimal_of(patient.red_cell_volume_ml)
        return (-ratio).exp()


@dataclass(frozen=True)
class ReplacementRequirement:
    kind: ReplacementKind
    exchange_ml: int
    unit_ml: int | None
    units: int
    supplied_ml: int

    @property
    def surplus_ml(self) -> int:
        return self.supplied_ml - self.exchange_ml


def replacement_requirement(procedure: TherapeuticProcedure, kind: ReplacementKind,
                            exchange_ml: int) -> ReplacementRequirement:
    """Whole replacement presentations covering ``exchange_ml``.

    Albumin or plasma replaces removed plasma volume for volume;
    donor units replace exchanged red-cell volume by their red-cell
    content. Depletion and photopheresis return the patient's own
    cells, so no replacement is counted for them.
    """
    require_int_range(exchange_ml, "exchange_ml", minimum=1, maximum=MAX_PROCESSED_ML,
                      message=f"exchange {exchange_ml}ml outside 1..{MAX_PROCESSED_ML}")
    _require_replacement_allowed(procedure, kind)
    unit_ml = kind.unit_ml
    if unit_ml is None:
        return ReplacementRequirement(kind, exchange_ml, None, 0, 0)
    units = -(-exchange_ml // unit_ml)
    return ReplacementRequirement(kind, exchange_ml, unit_ml, units, units * unit_ml)


