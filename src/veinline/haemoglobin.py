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

Variant patterns live in ``veinline.haemoglobin_variants``, indices
and bands in ``veinline.haemoglobin_indices``, HPLC reading in
``veinline.haemoglobin_hplc``, the screening pathway in
``veinline.haemoglobin_screening``, eligibility and labelling in
``veinline.haemoglobin_labelling``, and confirmed records with
prevalence in ``veinline.haemoglobin_records``; their public names
are re-exported here so existing callers keep working.
"""

from __future__ import annotations

from veinline.haemoglobin_hplc import (
    HplcFractions,
    HplcInterpretation,
    interpret_hplc,
    validate_hplc,
)
from veinline.haemoglobin_indices import (
    FRACTION_BAND_PCT,
    HB_BAND_G_DL,
    HBA2_RAISED_ABOVE_PCT,
    HBF_RAISED_ABOVE_PCT,
    HCT_BAND_PCT,
    HYPERCHROMIC_ABOVE_PG,
    HYPOCHROMIC_BELOW_PG,
    MACROCYTIC_ABOVE_FL,
    MCH_BAND_PG,
    MCHC_BAND_G_DL,
    MCV_BAND_FL,
    MENTZER_LINE,
    MICROCYTIC_BELOW_FL,
    RBC_BAND,
    MentzerReading,
    RedCellIndices,
    derive_indices,
    mentzer_reading,
    parse_exact,
    validate_indices,
)
from veinline.haemoglobin_labelling import (
    HB_FLOOR_G_DL,
    LabelDecision,
    LabelPurpose,
    VariantEligibility,
    unit_label,
    variant_eligibility,
)
from veinline.haemoglobin_records import (
    ConfirmationMethod,
    PrevalenceRate,
    VariantRecord,
    carrier_rate,
    prevalence,
    validate_record,
)
from veinline.haemoglobin_screening import (
    ScreeningDecision,
    ScreeningStep,
    screen_donor,
)
from veinline.haemoglobin_variants import HbVariant
from veinline.validation import require_exact_in_band as require_in_band

__all__ = [
    "FRACTION_BAND_PCT", "HBA2_RAISED_ABOVE_PCT", "HBF_RAISED_ABOVE_PCT",
    "HB_BAND_G_DL", "HB_FLOOR_G_DL", "HCT_BAND_PCT", "HYPERCHROMIC_ABOVE_PG",
    "HYPOCHROMIC_BELOW_PG", "MACROCYTIC_ABOVE_FL", "MCHC_BAND_G_DL", "MCH_BAND_PG",
    "MCV_BAND_FL", "MENTZER_LINE", "MICROCYTIC_BELOW_FL", "RBC_BAND",
    "ConfirmationMethod", "HbVariant", "HplcFractions", "HplcInterpretation",
    "LabelDecision", "LabelPurpose", "MentzerReading", "PrevalenceRate",
    "RedCellIndices", "ScreeningDecision", "ScreeningStep", "VariantEligibility",
    "VariantRecord", "carrier_rate", "derive_indices", "interpret_hplc",
    "mentzer_reading", "parse_exact", "prevalence", "require_in_band", "screen_donor",
    "unit_label", "validate_hplc", "validate_indices", "validate_record",
    "variant_eligibility",
]
