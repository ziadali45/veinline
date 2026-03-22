"""Variant eligibility and unit labelling by confirmed pattern.

Trait carriers donate at the ordinary haemoglobin floor for general
use; only a confirmed normal pattern earns neonatal, exchange, or
intrauterine labelling, and untested is never negative. Split from
``veinline.haemoglobin``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.haemoglobin_indices import HB_BAND_G_DL
from veinline.haemoglobin_variants import HbVariant
from veinline.records import Reasoned
from veinline.validation import ParseableEnum
from veinline.validation import require_exact_in_band as require_in_band

# Donor haemoglobin floors in g/dL, mirroring the g/L policy in
# donors.EligibilityPolicy (125 female / 135 male); unspecified
# takes the male floor, the cautious reading.
HB_FLOOR_G_DL = {"female": Fraction(25, 2), "male": Fraction(27, 2),
                 "unspecified": Fraction(27, 2)}


@dataclass(frozen=True)
class VariantEligibility(Reasoned):
    """Whether this variant may donate, and how its units may label."""

    variant: HbVariant
    eligible: bool  # may donate at the measured haemoglobin
    sickle_negative: bool
    neonatal_label: bool
    exchange_label: bool  # red-cell exchange labelling


def variant_eligibility(variant: HbVariant, *, haemoglobin_g_dl: Fraction,
                        sex: str = "unspecified") -> VariantEligibility:
    """Eligibility by variant at the donor's measured haemoglobin.

    Trait is not a deferral: carriers donate at the ordinary floor
    and their units serve general recipients. Disease defers
    outright, whatever today's haemoglobin reads, because donation
    on top of chronic haemolysis harms the donor. Only a confirmed
    normal pattern earns the neonatal/exchange label; a non-sickle
    trait unit is sickle-negative in fact but is not labelled so
    for those recipients, whose units must be variant-free, not
    merely S-free.
    """
    require_in_band(haemoglobin_g_dl, "haemoglobin", HB_BAND_G_DL)
    floor = HB_FLOOR_G_DL.get(sex)
    if floor is None:
        reject(f"sex {sex!r} is not female, male, or unspecified", "bad_sex")
    reasons: list[str] = []
    if variant.is_disease:
        reasons.append("variant_disease_defers")
    if haemoglobin_g_dl < floor:
        reasons.append("haemoglobin_below_donor_floor")
    if variant.is_trait:
        reasons.append("trait_may_donate_general_use_only")
    return VariantEligibility(
        variant=variant, eligible=not (variant.is_disease or haemoglobin_g_dl < floor),
        sickle_negative=not variant.carries_sickle,
        neonatal_label=variant is HbVariant.AA,
        exchange_label=variant is HbVariant.AA, reason_codes=tuple(reasons))


class LabelPurpose(ParseableEnum):
    GENERAL = "general"
    NEONATAL = "neonatal"
    EXCHANGE = "exchange"  # red-cell exchange transfusion
    INTRAUTERINE = "intrauterine"

    @property
    def needs_sickle_negative(self) -> bool:
        return self is not LabelPurpose.GENERAL


@dataclass(frozen=True)
class LabelDecision(Reasoned):
    purpose: LabelPurpose
    allowed: bool
    sickle_negative: bool | None  # None: never tested, unknown
    label_text: str


def unit_label(variant: HbVariant | None, purpose: LabelPurpose) -> LabelDecision:
    """May a unit from this donor carry the label ``purpose`` needs?

    Untested is not negative: a donor with no confirmed pattern
    supplies general units labelled as untested, and neonatal,
    exchange, and intrauterine units never come from them. A
    disease-pattern unit should not exist -- the donor was
    deferred -- so it is refused for every purpose and quarantined
    by the caller, not quietly issued to a general recipient.
    """
    if variant is None:
        allowed = not purpose.needs_sickle_negative
        return LabelDecision(purpose, allowed, None,
                             "haemoglobin variant not tested",
                             reason_codes=() if allowed else ("variant_untested",))
    if variant.is_disease:
        return LabelDecision(purpose, False, not variant.carries_sickle,
                             f"{variant.label} - do not issue",
                             reason_codes=("variant_disease_unit",))
    if variant is HbVariant.AA:
        return LabelDecision(purpose, True, True,
                             "sickle-negative (HbAA confirmed)", reason_codes=())
    if purpose.needs_sickle_negative:
        return LabelDecision(purpose, False, not variant.carries_sickle,
                             f"{variant.label} - not for {purpose.value} use",
                             reason_codes=("variant_present",) if not variant.carries_sickle
                             else ("sickle_trait_present",))
    text = (f"{variant.label} - not sickle-negative" if variant.carries_sickle
            else f"{variant.label} - sickle-negative, variant present")
    return LabelDecision(purpose, True, not variant.carries_sickle, text,
                         reason_codes=("trait_general_use_only",))

