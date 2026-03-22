"""Donor screening pathway: indices, iron studies, HPLC, confirmation.

Microcytic-hypochromic indices split on the Mentzer line, an HPLC
suggestion always needs confirmation before it is recorded as the
donor's variant, and a confirmed disease pattern refers. Split from
``veinline.haemoglobin``, which re-exports these names.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from veinline.haemoglobin_hplc import (
    HplcFractions,
    HplcInterpretation,
    interpret_hplc,
)
from veinline.haemoglobin_indices import (
    MentzerReading,
    RedCellIndices,
    mentzer_reading,
    validate_indices,
)
from veinline.haemoglobin_variants import HbVariant
from veinline.validation import ParseableEnum


class ScreeningStep(ParseableEnum):
    NO_FURTHER_ACTION = "no_further_action"
    IRON_STUDIES_FIRST = "iron_studies_first"
    HPLC_REQUIRED = "hplc_required"
    CONFIRMATION_REQUIRED = "confirmation_required"
    CONFIRMED = "confirmed"
    REFER_HAEMATOLOGY = "refer_haematology"


@dataclass(frozen=True)
class ScreeningDecision:
    step: ScreeningStep
    mentzer_index: Fraction
    mentzer_reading: MentzerReading
    suggested: HbVariant | None
    reasons: tuple[str, ...]
    next_tests: tuple[str, ...]  # ordered follow-up tests

    @property
    def action_needed(self) -> bool:
        """Open step, or a variant pattern (even confirmed trait)."""
        if self.step not in (ScreeningStep.NO_FURTHER_ACTION, ScreeningStep.CONFIRMED):
            return True
        return self.suggested is not None and self.suggested is not HbVariant.AA


def screen_donor(indices: RedCellIndices, *, ferritin_ng_ml: Fraction | None = None,
                 hplc: HplcFractions | None = None,
                 confirmed: HbVariant | None = None) -> ScreeningDecision:
    """Indices -> (iron studies) -> HPLC -> confirmation, in order.

    A confirmed disease pattern refers; a confirmed trait or normal
    pattern closes screening. Unconfirmed, microcytic-hypochromic
    indices split on the Mentzer line: thalassaemia-side goes
    straight to HPLC, iron-side checks ferritin first (iron
    deficiency is commoner and reversible), and an HPLC suggestion
    always needs a second sample or genotype before it is recorded
    as the donor's variant. Normal indices with no HPLC close
    screening -- but a normal HPLC beside thalassaemia-side indices
    points at alpha-thalassaemia, which HPLC cannot see, so that
    combination goes to genotype confirmation instead of closing.
    """
    validate_indices(indices)
    reading = mentzer_reading(indices)

    def decide(step: ScreeningStep, suggested: HbVariant | None,
               reasons: tuple[str, ...], tests: tuple[str, ...]) -> ScreeningDecision:
        return ScreeningDecision(step, indices.mentzer_index, reading,
                                 suggested, reasons, tests)

    if confirmed is not None:
        step = (ScreeningStep.REFER_HAEMATOLOGY if confirmed.is_disease
                else ScreeningStep.CONFIRMED)
        reason = "confirmed_disease_pattern" if confirmed.is_disease \
            else "confirmed_pattern_recorded"
        tests = ("haematology_referral",) if confirmed.is_disease else ()
        return decide(step, confirmed, (reason,), tests)
    if hplc is not None:
        return _hplc_decision(decide, indices, reading, interpret_hplc(hplc))
    if not indices.microcytic_hypochromic:
        return decide(ScreeningStep.NO_FURTHER_ACTION, None,
                      ("indices_not_microcytic_hypochromic",), ())
    return _indices_decision(decide, reading, ferritin_ng_ml)


_Decide = Callable[[ScreeningStep, "HbVariant | None", tuple[str, ...],
                    tuple[str, ...]], ScreeningDecision]


def _hplc_decision(decide: _Decide, indices: RedCellIndices, reading: MentzerReading,
                   read: HplcInterpretation) -> ScreeningDecision:
    """Screening once HPLC exists: confirm, genotype, or close."""
    if read.suggested is HbVariant.AA and indices.microcytic_hypochromic \
            and reading is MentzerReading.THALASSAEMIA_LIKELY:
        return decide(ScreeningStep.CONFIRMATION_REQUIRED, HbVariant.ALPHA_THAL_TRAIT,
                    ("normal_hplc", "thalassaemia_side_indices"),
                    ("alpha_globin_genotype",))
    if read.needs_confirmation:
        return decide(ScreeningStep.CONFIRMATION_REQUIRED, read.suggested, read.reasons,
                    ("second_sample_hplc", "globin_genotype"))
    if read.suggested is None:
        return decide(ScreeningStep.CONFIRMATION_REQUIRED, None, read.reasons,
                    ("repeat_hplc", "globin_genotype"))
    return decide(ScreeningStep.NO_FURTHER_ACTION, HbVariant.AA, read.reasons, ())


def _indices_decision(decide: _Decide, reading: MentzerReading,
                      ferritin_ng_ml: Fraction | None) -> ScreeningDecision:
    """Microcytic-hypochromic, no HPLC yet: split on Mentzer/ferritin."""
    if reading is MentzerReading.THALASSAEMIA_LIKELY:
        return decide(ScreeningStep.HPLC_REQUIRED, None,
                    ("microcytic_hypochromic", "mentzer_below_13"), ("hplc",))
    if reading is MentzerReading.INDETERMINATE:
        return decide(ScreeningStep.HPLC_REQUIRED, None,
                    ("microcytic_hypochromic", "mentzer_on_13"), ("hplc", "ferritin"))
    if ferritin_ng_ml is None:
        return decide(ScreeningStep.IRON_STUDIES_FIRST, None,
                    ("microcytic_hypochromic", "mentzer_above_13"), ("ferritin",))
    if ferritin_ng_ml < Fraction(15):
        return decide(ScreeningStep.IRON_STUDIES_FIRST, None,
                    ("iron_deficient", "mentzer_above_13"),
                    ("iron_repletion", "repeat_indices"))
    return decide(ScreeningStep.HPLC_REQUIRED, None,
                ("microcytic_hypochromic", "iron_replete"), ("hplc",))

