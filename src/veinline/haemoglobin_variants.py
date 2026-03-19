"""Confirmed haemoglobin variant patterns and their policy flags.

Trait carriers may donate whole blood at the ordinary haemoglobin
floor, but their red cells are never sickle-negative nor labelled
for neonatal/exchange use; homozygous and compound disease states
do not donate. Split from ``veinline.haemoglobin``, which
re-exports these names.
"""

from __future__ import annotations

from veinline.validation import ParseableEnum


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

