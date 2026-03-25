"""Red-cell indices and recordable bands, exact fractions only.

Every index is an exact ``Fraction`` so a Mentzer index on 13 or an
MCV on 80 fL lands on the same side of its line on every machine.
Values outside their recordable band are refused, never clamped: a
misplaced decimal is a data-entry error.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.validation import ParseableEnum
from veinline.validation import require_exact_in_band as require_in_band

# Recordable bands: outside them a value is a wrong unit or a
# misplaced decimal, refused rather than screened.
MCV_BAND_FL, MCH_BAND_PG = (Fraction(40), Fraction(140)), (Fraction(10), Fraction(50))
MCHC_BAND_G_DL, RBC_BAND = (Fraction(20), Fraction(45)), (Fraction(1), Fraction(9))
HB_BAND_G_DL, HCT_BAND_PCT = (Fraction(3), Fraction(22)), (Fraction(10), Fraction(70))
FRACTION_BAND_PCT = (Fraction(0), Fraction(100))
MICROCYTIC_BELOW_FL, MACROCYTIC_ABOVE_FL = Fraction(80), Fraction(100)
HYPOCHROMIC_BELOW_PG, HYPERCHROMIC_ABOVE_PG = Fraction(27), Fraction(33)
MENTZER_LINE, HBF_RAISED_ABOVE_PCT = Fraction(13), Fraction(2)
HBA2_RAISED_ABOVE_PCT = Fraction(7, 2)  # 3.5%: beta-thal trait line


def parse_exact(text: str, field: str, band: tuple[Fraction, Fraction]) -> Fraction:
    """Parse one exact decimal inside ``band``; floats never enter."""
    try:
        value = Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"{field} {text!r} is not a number", f"bad_{field}")
    return require_in_band(value, field, band)


def _band_class(value: Fraction, below: Fraction, above: Fraction,
                names: tuple[str, str, str]) -> str:
    if value < below:
        return names[0]
    return names[2] if value > above else names[1]


@dataclass(frozen=True)
class RedCellIndices:
    """One FBC's red-cell indices, exact: MCV fL, MCH pg, MCHC and
    haemoglobin g/dL, RBC x10^12/L, haematocrit percent."""

    mcv_fl: Fraction
    mch_pg: Fraction
    mchc_g_dl: Fraction
    rbc_10e12_l: Fraction
    haemoglobin_g_dl: Fraction
    haematocrit_pct: Fraction

    @property
    def mentzer_index(self) -> Fraction:
        """MCV / RBC: below 13 favours thalassaemia trait over iron
        deficiency in a microcytic donor; above 13 favours iron."""
        return self.mcv_fl / self.rbc_10e12_l

    @property
    def england_fraser(self) -> Fraction:
        """MCV - RBC - 5*Hb - 3.4; negative favours thalassaemia."""
        return (self.mcv_fl - self.rbc_10e12_l - 5 * self.haemoglobin_g_dl - Fraction(17, 5))

    @property
    def shine_lal(self) -> Fraction:
        """MCV^2 * MCH / 100; below 1530 favours thalassaemia trait."""
        return self.mcv_fl * self.mcv_fl * self.mch_pg / 100

    @property
    def size_class(self) -> str:
        return _band_class(self.mcv_fl, MICROCYTIC_BELOW_FL, MACROCYTIC_ABOVE_FL,
                           ("microcytic", "normocytic", "macrocytic"))

    @property
    def chromia_class(self) -> str:
        return _band_class(self.mch_pg, HYPOCHROMIC_BELOW_PG, HYPERCHROMIC_ABOVE_PG,
                           ("hypochromic", "normochromic", "hyperchromic"))

    @property
    def microcytic_hypochromic(self) -> bool:
        return self.size_class == "microcytic" and self.chromia_class == "hypochromic"


def require_fraction_fields(record: object, names: tuple[str, ...]) -> None:
    """Each named ``<name>_pct`` fraction inside 0-100 percent."""
    for name in names:
        require_in_band(getattr(record, f"{name}_pct"), name, FRACTION_BAND_PCT)


def validate_indices(indices: RedCellIndices) -> RedCellIndices:
    bands = (("mcv_fl", "mcv", MCV_BAND_FL), ("mch_pg", "mch", MCH_BAND_PG),
             ("mchc_g_dl", "mchc", MCHC_BAND_G_DL), ("rbc_10e12_l", "rbc", RBC_BAND),
             ("haemoglobin_g_dl", "haemoglobin", HB_BAND_G_DL),
             ("haematocrit_pct", "haematocrit", HCT_BAND_PCT))
    for attr, field, band in bands:
        require_in_band(getattr(indices, attr), field, band)
    return indices


def derive_indices(*, haemoglobin_g_dl: Fraction, haematocrit_pct: Fraction,
                   rbc_10e12_l: Fraction) -> RedCellIndices:
    """MCV/MCH/MCHC from Hb, haematocrit and RBC count, exactly.

    MCV = Hct(%) x 10 / RBC, MCH = Hb x 10 / RBC,
    MCHC = Hb x 100 / Hct(%). The derived triple is then held to
    the same recordable bands as a measured one, so inconsistent
    inputs (a haematocrit typed as a proportion) refuse here.
    """
    require_in_band(haemoglobin_g_dl, "haemoglobin", HB_BAND_G_DL)
    require_in_band(haematocrit_pct, "haematocrit", HCT_BAND_PCT)
    require_in_band(rbc_10e12_l, "rbc", RBC_BAND)
    return validate_indices(RedCellIndices(
        mcv_fl=haematocrit_pct * 10 / rbc_10e12_l,
        mch_pg=haemoglobin_g_dl * 10 / rbc_10e12_l,
        mchc_g_dl=haemoglobin_g_dl * 100 / haematocrit_pct,
        rbc_10e12_l=rbc_10e12_l, haemoglobin_g_dl=haemoglobin_g_dl,
        haematocrit_pct=haematocrit_pct))


class MentzerReading(ParseableEnum):
    THALASSAEMIA_LIKELY = "thalassaemia_likely"
    IRON_DEFICIENCY_LIKELY = "iron_deficiency_likely"
    INDETERMINATE = "indeterminate"  # exactly on the 13 line


def mentzer_reading(indices: RedCellIndices) -> MentzerReading:
    """Read the Mentzer index; exactly 13 decides nothing."""
    if indices.mentzer_index < MENTZER_LINE:
        return MentzerReading.THALASSAEMIA_LIKELY
    if indices.mentzer_index > MENTZER_LINE:
        return MentzerReading.IRON_DEFICIENCY_LIKELY
    return MentzerReading.INDETERMINATE

