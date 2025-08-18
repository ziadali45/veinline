"""Haemoglobin variants and thalassaemia screening for donors.

Every index and fraction is an exact ``Fraction``: a Mentzer index
on 13, an HbA2 on 3.5%, or an MCV on 80 fL must land on the same
side of its line on every machine, and prevalence is exact counts
over exact denominators. Floats never enter; ``72.5`` parses
straight to a fraction and is refused outside its recordable band
rather than clamped -- a misplaced decimal is a data-entry error.

Variant policy (documented here and nowhere else): trait carriers
(HbAS/AC/AE/AD, beta-thalassaemia trait) may donate whole blood at
the ordinary haemoglobin floor, but their red cells are never
sickle-negative nor labelled for neonatal/exchange use. Homozygous
and compound states (HbSS, HbSC, thalassaemia major/intermedia,
HbH) do not donate: their anaemia/haemolysis endangers donor first.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.validation import ParseableEnum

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


class HbVariant(ParseableEnum):
    """A donor's confirmed haemoglobin pattern, HPLC/genotype read."""

    AA = "aa"  # normal adult pattern, no variant detected
    AS = "as"  # sickle cell trait
    SS = "ss"  # sickle cell disease
    AC = "ac"  # HbC trait
    CC = "cc"  # HbC disease
    SC = "sc"  # HbSC disease (compound heterozygous)
    AE = "ae"  # HbE trait
    EE = "ee"  # HbE disease (homozygous)
    AD = "ad"  # HbD trait (D-Punjab/Los Angeles)
    BETA_THAL_TRAIT = "beta_thal_trait"
    BETA_THAL_MAJOR = "beta_thal_major"
    BETA_THAL_INTERMEDIA = "beta_thal_intermedia"
    S_BETA_THAL = "s_beta_thal"  # HbS/beta-thalassaemia
    ALPHA_THAL_TRAIT = "alpha_thal_trait"
    HBH = "hbh"  # HbH disease (three alpha genes deleted)

    @property
    def carries_sickle(self) -> bool:
        """Any HbS at all disqualifies a unit as sickle-negative."""
        return self in (HbVariant.AS, HbVariant.SS, HbVariant.SC,
                        HbVariant.S_BETA_THAL)

    @property
    def is_trait(self) -> bool:
        return self in (HbVariant.AS, HbVariant.AC, HbVariant.AE,
                        HbVariant.AD, HbVariant.BETA_THAL_TRAIT,
                        HbVariant.ALPHA_THAL_TRAIT)

    @property
    def is_disease(self) -> bool:
        return self not in (HbVariant.AA,) and not self.is_trait

    @property
    def label(self) -> str:
        return _VARIANT_LABELS[self]


_VARIANT_LABELS = {
    HbVariant.AA: "HbAA (normal)", HbVariant.AS: "HbAS (sickle trait)",
    HbVariant.SS: "HbSS (sickle cell disease)", HbVariant.AC: "HbAC (HbC trait)",
    HbVariant.CC: "HbCC (HbC disease)", HbVariant.SC: "HbSC disease",
    HbVariant.AE: "HbAE (HbE trait)", HbVariant.EE: "HbEE (HbE disease)",
    HbVariant.AD: "HbAD (HbD trait)", HbVariant.HBH: "HbH disease",
    HbVariant.BETA_THAL_TRAIT: "beta-thalassaemia trait",
    HbVariant.BETA_THAL_MAJOR: "beta-thalassaemia major",
    HbVariant.BETA_THAL_INTERMEDIA: "beta-thalassaemia intermedia",
    HbVariant.S_BETA_THAL: "HbS/beta-thalassaemia",
    HbVariant.ALPHA_THAL_TRAIT: "alpha-thalassaemia trait"}


def parse_exact(text: str, field: str, band: tuple[Fraction, Fraction]) -> Fraction:
    """Parse one exact decimal inside ``band``; floats never enter."""
    try:
        value = Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"{field} {text!r} is not a number", f"bad_{field}")
    return require_in_band(value, field, band)


def require_in_band(value: Fraction, field: str,
                    band: tuple[Fraction, Fraction]) -> Fraction:
    if not isinstance(value, Fraction):
        reject(f"{field} must be an exact Fraction", f"{field}_not_exact")
    if not band[0] <= value <= band[1]:
        reject(f"{field} {value} is outside the recordable range "
               f"{band[0]} to {band[1]}", f"implausible_{field}")
    return value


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
        return (self.mcv_fl - self.rbc_10e12_l
                - 5 * self.haemoglobin_g_dl - Fraction(17, 5))

    @property
    def shine_lal(self) -> Fraction:
        """MCV^2 * MCH / 100; below 1530 favours thalassaemia trait."""
        return self.mcv_fl * self.mcv_fl * self.mch_pg / 100

    @property
    def size_class(self) -> str:
        if self.mcv_fl < MICROCYTIC_BELOW_FL:
            return "microcytic"
        return "macrocytic" if self.mcv_fl > MACROCYTIC_ABOVE_FL else "normocytic"

    @property
    def chromia_class(self) -> str:
        if self.mch_pg < HYPOCHROMIC_BELOW_PG:
            return "hypochromic"
        return "hyperchromic" if self.mch_pg > HYPERCHROMIC_ABOVE_PG else "normochromic"

    @property
    def microcytic_hypochromic(self) -> bool:
        return self.size_class == "microcytic" and self.chromia_class == "hypochromic"


def validate_indices(indices: RedCellIndices) -> RedCellIndices:
    require_in_band(indices.mcv_fl, "mcv", MCV_BAND_FL)
    require_in_band(indices.mch_pg, "mch", MCH_BAND_PG)
    require_in_band(indices.mchc_g_dl, "mchc", MCHC_BAND_G_DL)
    require_in_band(indices.rbc_10e12_l, "rbc", RBC_BAND)
    require_in_band(indices.haemoglobin_g_dl, "haemoglobin", HB_BAND_G_DL)
    require_in_band(indices.haematocrit_pct, "haematocrit", HCT_BAND_PCT)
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
