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

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Noted, Reasoned, RecordedBy
from veinline.validation import ParseableEnum, require_identifier, require_text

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
