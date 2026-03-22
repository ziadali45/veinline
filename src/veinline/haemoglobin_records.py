"""Confirmed variant records and exact prevalence rates.

One donor's confirmed pattern with the indices and HPLC summary
fractions behind it, validated against itself, and exact prevalence
over screened donors. Split from ``veinline.haemoglobin``, which
re-exports these names.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from veinline.failures import reject
from veinline.haemoglobin_indices import (
    FRACTION_BAND_PCT,
    HBA2_RAISED_ABOVE_PCT,
    RedCellIndices,
    validate_indices,
)
from veinline.haemoglobin_variants import HbVariant
from veinline.records import Noted, RecordedBy
from veinline.validation import ParseableEnum, require_identifier, require_text
from veinline.validation import require_exact_in_band as require_in_band


class ConfirmationMethod(ParseableEnum):
    HPLC = "hplc"
    SECOND_SAMPLE_HPLC = "second_sample_hplc"
    GLOBIN_GENOTYPE = "globin_genotype"
    ISOELECTRIC_FOCUSING = "isoelectric_focusing"


@dataclass(frozen=True)
class VariantRecord(Noted, RecordedBy):
    """One donor's confirmed variant pattern with its indices.

    The HPLC summary fractions travel with the record (A2, F, and
    the aggregate variant peak) so the confirmation can be audited
    against the pattern it claims without re-running the sample.
    """

    record_id: str
    donor_id: str  # registered donor this pattern belongs to
    variant: HbVariant
    tested_on: date
    method: ConfirmationMethod
    indices: RedCellIndices
    hba2_pct: Fraction
    hbf_pct: Fraction
    variant_pct: Fraction

    @property
    def mentzer_index(self) -> Fraction:
        return self.indices.mentzer_index


def _pattern_refusal(record: VariantRecord) -> str | None:
    """Why the fractions contradict the claimed variant, if they do."""
    variant, peak = record.variant, record.variant_pct
    if variant is HbVariant.AA and peak >= Fraction(10):
        return "normal pattern cannot carry a variant peak"
    if variant.is_trait and variant not in (HbVariant.BETA_THAL_TRAIT,
                                            HbVariant.ALPHA_THAL_TRAIT) \
            and not Fraction(10) <= peak <= Fraction(55):
        return "trait peak outside 10-55%"
    if variant.is_disease and peak < Fraction(40) \
            and variant not in (HbVariant.BETA_THAL_MAJOR,
                                HbVariant.BETA_THAL_INTERMEDIA, HbVariant.HBH):
        return "disease pattern needs a dominant variant peak"
    if variant is HbVariant.BETA_THAL_TRAIT \
            and record.hba2_pct <= HBA2_RAISED_ABOVE_PCT:
        return "beta-thalassaemia trait needs raised HbA2"
    if variant is HbVariant.ALPHA_THAL_TRAIT \
            and record.hba2_pct > HBA2_RAISED_ABOVE_PCT:
        return "raised HbA2 points at beta, not alpha, trait"
    return None


def validate_record(record: VariantRecord, *, today: date) -> VariantRecord:
    """Normalise a record, refusing captures that contradict themselves."""
    validate_indices(record.indices)
    for field in ("hba2", "hbf", "variant"):
        require_in_band(getattr(record, f"{field}_pct"), field, FRACTION_BAND_PCT)
    if record.tested_on > today:
        reject(f"tested_on {record.tested_on.isoformat()} is in the future",
               "future_tested_on")
    refusal = _pattern_refusal(record)
    if refusal is not None:
        reject(f"{record.variant.label}: {refusal}", "variant_pattern_mismatch")
    return replace(record, record_id=require_identifier(record.record_id, "record_id"),
                   donor_id=require_identifier(record.donor_id, "donor_id"),
                   recorded_by=require_text(record.recorded_by, "actor"),
                   notes=record.notes.strip())


@dataclass(frozen=True)
class PrevalenceRate:
    """Exact prevalence of one variant among screened donors."""

    variant: HbVariant
    donors: int
    screened: int  # denominator: donors screened

    @property
    def rate(self) -> Fraction:
        return Fraction(self.donors, self.screened)

    @property
    def percent(self) -> Fraction:
        return self.rate * 100

    @property
    def per_1000(self) -> Fraction:
        return self.rate * 1000

    @property
    def one_in(self) -> Fraction | None:
        """``1 in N`` denominator, exact; None when never observed."""
        return Fraction(self.screened, self.donors) if self.donors else None


def prevalence(counts: Mapping[HbVariant, int], screened: int) -> tuple[PrevalenceRate, ...]:
    """Exact rates per variant, commonest first, zero counts kept.

    The denominator is donors screened, not donors with a variant:
    dividing by positives would inflate every rate and hide how
    much of the panel the screening actually covered.
    """
    if screened <= 0:
        reject("prevalence needs at least one screened donor", "no_screened_donors")
    for variant, count in counts.items():
        if count < 0:
            reject(f"count for {variant.value} is negative", "negative_variant_count")
    if sum(counts.values()) > screened:
        reject("variant counts exceed donors screened", "counts_exceed_screened")
    rates = [PrevalenceRate(variant, counts.get(variant, 0), screened)
             for variant in HbVariant]
    rates.sort(key=lambda rate: (-rate.donors, rate.variant.value))
    return tuple(rates)


def carrier_rate(counts: Mapping[HbVariant, int], screened: int) -> Fraction:
    """Exact share of screened donors carrying any trait pattern."""
    traits = sum(count for variant, count in counts.items() if variant.is_trait)
    prevalence(counts, screened)  # same refusals as the per-variant rates
    return Fraction(traits, screened)

