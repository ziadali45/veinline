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
