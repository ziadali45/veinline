"""HPLC haemoglobin fractions and pattern interpretation.

One HPLC run's exact fractions and what pattern they suggest; a
suggestion is never a confirmation alone, and ambiguous patterns
stay unsuggested for the laboratory. Split from
``veinline.haemoglobin``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.haemoglobin_indices import (
    FRACTION_BAND_PCT,
    HBA2_RAISED_ABOVE_PCT,
    HBF_RAISED_ABOVE_PCT,
)
from veinline.haemoglobin_variants import HbVariant
from veinline.validation import require_exact_in_band as require_in_band


@dataclass(frozen=True)
class HplcFractions:
    """Haemoglobin fractions from one HPLC run, percent, exact.

    HbE co-elutes in the HbA2 window, so ``hbe_pct`` is the peak
    the laboratory resolved as E; beta-thal trait is never called
    off a peak already claimed by E."""

    hba_pct: Fraction
    hba2_pct: Fraction
    hbf_pct: Fraction
    hbs_pct: Fraction = Fraction(0)
    hbc_pct: Fraction = Fraction(0)
    hbe_pct: Fraction = Fraction(0)
    hbd_pct: Fraction = Fraction(0)

    @property
    def total_pct(self) -> Fraction:
        return (self.hba_pct + self.hba2_pct + self.hbf_pct + self.hbs_pct
                + self.hbc_pct + self.hbe_pct + self.hbd_pct)

    @property
    def variant_pct(self) -> Fraction:
        """S+C+E+D: everything that is not A, A2, or F."""
        return self.hbs_pct + self.hbc_pct + self.hbe_pct + self.hbd_pct


def validate_hplc(fractions: HplcFractions) -> HplcFractions:
    for name in ("hba", "hba2", "hbf", "hbs", "hbc", "hbe", "hbd"):
        require_in_band(getattr(fractions, f"{name}_pct"), name, FRACTION_BAND_PCT)
    # Fractions of one run must account for the whole sample; a
    # total far from 100 means a peak was dropped or double-counted.
    if not Fraction(95) <= fractions.total_pct <= Fraction(105):
        reject(f"HPLC fractions total {fractions.total_pct}%, not ~100%",
               "hplc_total_implausible")
    return fractions


@dataclass(frozen=True)
class HplcInterpretation:
    """What one HPLC pattern suggests; never a confirmation alone."""

    suggested: HbVariant | None
    reasons: tuple[str, ...]

    @property
    def needs_confirmation(self) -> bool:
        return self.suggested is not None and self.suggested is not HbVariant.AA


def interpret_hplc(fractions: HplcFractions) -> HplcInterpretation:
    """Suggest a variant from fraction pattern; ambiguous stays None.

    Trait keeps majority HbA beside 25-45% variant; disease loses
    HbA. Neither pattern stays unsuggested for the laboratory --
    guessing a genotype is how trait gets mislabelled as disease."""
    f = validate_hplc(fractions)
    a_present = f.hba_pct >= Fraction(40)
    peaks = {HbVariant.AS: f.hbs_pct, HbVariant.AC: f.hbc_pct,
             HbVariant.AE: f.hbe_pct, HbVariant.AD: f.hbd_pct}
    raised = [variant for variant, pct in peaks.items() if pct >= Fraction(10)]
    read = HplcInterpretation(HbVariant.AA, ("normal_pattern",))
    if f.hbs_pct >= Fraction(20) and f.hbc_pct >= Fraction(20):
        read = HplcInterpretation(HbVariant.SC, ("hbs_and_hbc_both_raised",
                                                 "hba_present" if a_present else "hba_absent"))
    elif len(raised) > 1:
        read = HplcInterpretation(None, ("multiple_variant_peaks",))
    elif raised:
        read = _single_peak_read(raised[0], peaks[raised[0]], f, a_present)
    elif f.hba2_pct > HBA2_RAISED_ABOVE_PCT:
        reasons = ("hba2_raised", "hbf_raised") if f.hbf_pct > HBF_RAISED_ABOVE_PCT \
            else ("hba2_raised",)
        read = HplcInterpretation(HbVariant.BETA_THAL_TRAIT, reasons)
    elif f.hbf_pct > HBF_RAISED_ABOVE_PCT:
        read = HplcInterpretation(None, ("hbf_raised_without_variant",))
    return read


def _single_peak_read(trait: HbVariant, pct: Fraction, f: HplcFractions,
                      a_present: bool) -> HplcInterpretation:
    """One variant peak: trait beside HbA, disease without it."""
    disease = {HbVariant.AS: HbVariant.SS, HbVariant.AC: HbVariant.CC,
               HbVariant.AE: HbVariant.EE}.get(trait)
    if a_present and pct <= Fraction(50):
        return HplcInterpretation(trait, (f"{trait.value}_peak_with_hba",))
    if disease is not None and not a_present and pct >= Fraction(60):
        if trait is HbVariant.AS and f.hba2_pct > HBA2_RAISED_ABOVE_PCT:
            return HplcInterpretation(HbVariant.S_BETA_THAL,
                                      ("hbs_dominant", "hba2_raised"))
        return HplcInterpretation(disease, (f"{trait.value}_peak_without_hba",))
    return HplcInterpretation(None, ("variant_peak_pattern_ambiguous",))

