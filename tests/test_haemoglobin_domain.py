"""Haemoglobin domain: exact indices, Mentzer line, variant classes."""

from datetime import date
from fractions import Fraction

import pytest

from conftest import refused
from veinline import haemoglobin as hb


def indices(mcv: str = "72", mch: str = "22", rbc: str = "6",
            hb_g_dl: str = "13.2", hct: str = "43.2") -> hb.RedCellIndices:
    return hb.validate_indices(hb.RedCellIndices(
        Fraction(mcv), Fraction(mch), Fraction(33), Fraction(rbc),
        Fraction(hb_g_dl), Fraction(hct)))


def test_mentzer_exact_and_on_the_line() -> None:
    assert indices().mentzer_index == Fraction(12)  # 72/6, thal trait pattern
    assert hb.mentzer_reading(indices()) is hb.MentzerReading.THALASSAEMIA_LIKELY
    iron = indices(mcv="72", rbc="4.5")
    assert iron.mentzer_index == Fraction(16)
    assert hb.mentzer_reading(iron) is hb.MentzerReading.IRON_DEFICIENCY_LIKELY
    on_line = indices(mcv="78", rbc="6")
    assert on_line.mentzer_index == Fraction(13)
    assert hb.mentzer_reading(on_line) is hb.MentzerReading.INDETERMINATE
    # A third that floats would blur: 65 / 5.2 is exactly 12.5.
    assert indices(mcv="65", rbc="5.2").mentzer_index == Fraction(25, 2)


def test_derived_indices_are_exact_fractions() -> None:
    derived = hb.derive_indices(haemoglobin_g_dl=Fraction(27, 2),
                                haematocrit_pct=Fraction(81, 2),
                                rbc_10e12_l=Fraction(9, 2))
    assert derived.mcv_fl == Fraction(90)  # 40.5*10/4.5
    assert derived.mch_pg == Fraction(30)  # 13.5*10/4.5
    assert derived.mchc_g_dl == Fraction(100, 3)  # 13.5*100/40.5, unrounded
    assert derived.size_class == "normocytic"
    assert derived.chromia_class == "normochromic"


def test_size_and_chromia_boundaries() -> None:
    assert indices(mcv="79.9").size_class == "microcytic"
    assert indices(mcv="80").size_class == "normocytic"
    assert indices(mcv="100").size_class == "normocytic"
    assert indices(mcv="100.1").size_class == "macrocytic"
    assert indices(mch="26.9").chromia_class == "hypochromic"
    assert indices(mch="27").chromia_class == "normochromic"
    assert indices(mch="33").chromia_class == "normochromic"
    assert indices(mch="33.1").chromia_class == "hyperchromic"
    assert indices().microcytic_hypochromic is True
    assert indices(mcv="90", mch="30").microcytic_hypochromic is False


def test_england_fraser_and_shine_lal_exact() -> None:
    sample = indices()  # 72 - 6 - 66 - 3.4
    assert sample.england_fraser == Fraction(-17, 5)
    assert sample.shine_lal == Fraction(72 * 72 * 22, 100)
    assert sample.shine_lal < 1530  # thalassaemia side of Shine-Lal

def hplc(**kw: str) -> hb.HplcFractions:
    base = {"hba_pct": "97", "hba2_pct": "2.5", "hbf_pct": "0.5"}
    return hb.HplcFractions(**{k: Fraction(v) for k, v in {**base, **kw}.items()})


def test_hplc_patterns_suggest_trait_disease_and_thal() -> None:
    as_read = hb.interpret_hplc(hplc(hba_pct="58", hbs_pct="39"))
    assert as_read.suggested is hb.HbVariant.AS and as_read.needs_confirmation
    ss = hb.interpret_hplc(hplc(hba_pct="0", hbs_pct="92", hbf_pct="5"))
    assert ss.suggested is hb.HbVariant.SS
    s_beta = hb.interpret_hplc(hplc(hba_pct="0", hbs_pct="88", hba2_pct="6", hbf_pct="6"))
    assert s_beta.suggested is hb.HbVariant.S_BETA_THAL
    sc = hb.interpret_hplc(hplc(hba_pct="0", hbs_pct="48", hbc_pct="47", hbf_pct="2"))
    assert sc.suggested is hb.HbVariant.SC
    thal = hb.interpret_hplc(hplc(hba_pct="93", hba2_pct="5.5", hbf_pct="1.5"))
    assert thal.suggested is hb.HbVariant.BETA_THAL_TRAIT
    assert thal.reasons == ("hba2_raised",)
    edge = hb.interpret_hplc(hplc(hba_pct="96.5", hba2_pct="3.5"))  # on line: not raised
    assert edge.suggested is hb.HbVariant.AA and not edge.needs_confirmation
    refused("hplc_total_implausible", lambda: hb.interpret_hplc(hplc(hba_pct="50")))


def test_screening_algorithm_order() -> None:
    thal_side = hb.screen_donor(indices())  # MCV72 MCH22 RBC6, Mentzer 12
    assert thal_side.step is hb.ScreeningStep.HPLC_REQUIRED
    assert thal_side.next_tests == ("hplc",) and thal_side.action_needed
    iron_side = indices(rbc="4.5")  # Mentzer 16
    assert hb.screen_donor(iron_side).step is hb.ScreeningStep.IRON_STUDIES_FIRST
    deficient = hb.screen_donor(iron_side, ferritin_ng_ml=Fraction(10))
    assert deficient.next_tests == ("iron_repletion", "repeat_indices")
    replete = hb.screen_donor(iron_side, ferritin_ng_ml=Fraction(60))
    assert replete.step is hb.ScreeningStep.HPLC_REQUIRED
    normal = hb.screen_donor(indices(mcv="90", mch="30", rbc="5"))
    assert normal.step is hb.ScreeningStep.NO_FURTHER_ACTION
    assert not normal.action_needed
    confirm = hb.screen_donor(indices(), hplc=hplc(hba_pct="58", hbs_pct="39"))
    assert confirm.step is hb.ScreeningStep.CONFIRMATION_REQUIRED
    assert confirm.suggested is hb.HbVariant.AS
    alpha = hb.screen_donor(indices(), hplc=hplc())
    assert alpha.suggested is hb.HbVariant.ALPHA_THAL_TRAIT
    assert alpha.next_tests == ("alpha_globin_genotype",)
    referred = hb.screen_donor(indices(), confirmed=hb.HbVariant.SS)
    assert referred.step is hb.ScreeningStep.REFER_HAEMATOLOGY
    closed = hb.screen_donor(indices(), confirmed=hb.HbVariant.AS)
    assert closed.step is hb.ScreeningStep.CONFIRMED
@pytest.mark.parametrize(("variant", "sickle", "trait", "disease"), [
    (hb.HbVariant.AA, False, False, False), (hb.HbVariant.AS, True, True, False),
    (hb.HbVariant.SS, True, False, True), (hb.HbVariant.AC, False, True, False),
    (hb.HbVariant.CC, False, False, True), (hb.HbVariant.SC, True, False, True),
    (hb.HbVariant.AE, False, True, False), (hb.HbVariant.EE, False, False, True),
    (hb.HbVariant.AD, False, True, False),
    (hb.HbVariant.BETA_THAL_TRAIT, False, True, False),
    (hb.HbVariant.BETA_THAL_MAJOR, False, False, True),
    (hb.HbVariant.S_BETA_THAL, True, False, True),
    (hb.HbVariant.HBH, False, False, True),
])
def test_variant_classes(variant: hb.HbVariant, sickle: bool, trait: bool,
                         disease: bool) -> None:
    assert variant.carries_sickle is sickle
    assert variant.is_trait is trait
    assert variant.is_disease is disease
    assert hb.HbVariant.parse(variant.value) is variant
    assert variant.label  # every pattern carries a display label


def test_parse_exact_refuses_floats_units_and_garbage() -> None:
    assert hb.parse_exact("72.5", "mcv", hb.MCV_BAND_FL) == Fraction(145, 2)
    refused("bad_mcv", lambda: hb.parse_exact("wide", "mcv", hb.MCV_BAND_FL))
    refused("implausible_mcv", lambda: hb.parse_exact("0.072", "mcv", hb.MCV_BAND_FL))
    refused("implausible_rbc", lambda: indices(rbc="60"))
    refused("mcv_not_exact", lambda: hb.require_in_band(
        72.0, "mcv", hb.MCV_BAND_FL))  # type: ignore[arg-type]


def test_eligibility_by_variant_and_floor() -> None:
    trait = hb.variant_eligibility(hb.HbVariant.AS, haemoglobin_g_dl=Fraction(14),
                                   sex="male")
    assert trait.eligible and not trait.sickle_negative
    assert not trait.neonatal_label and not trait.exchange_label
    assert trait.reason_codes == ("trait_may_donate_general_use_only",)
    low = hb.variant_eligibility(hb.HbVariant.AS, haemoglobin_g_dl=Fraction(13),
                                 sex="male")  # below 13.5 male floor
    assert not low.eligible
    assert "haemoglobin_below_donor_floor" in low.reason_codes
    female_edge = hb.variant_eligibility(hb.HbVariant.BETA_THAL_TRAIT,
                                         haemoglobin_g_dl=Fraction(25, 2), sex="female")
    assert female_edge.eligible and female_edge.sickle_negative
    assert not female_edge.neonatal_label  # S-free is not variant-free
    disease = hb.variant_eligibility(hb.HbVariant.SS, haemoglobin_g_dl=Fraction(15))
    assert not disease.eligible and "variant_disease_defers" in disease.reason_codes
    normal = hb.variant_eligibility(hb.HbVariant.AA, haemoglobin_g_dl=Fraction(14))
    assert normal.eligible and normal.neonatal_label and normal.exchange_label
    refused("bad_sex", lambda: hb.variant_eligibility(
        hb.HbVariant.AA, haemoglobin_g_dl=Fraction(14), sex="other"))


def test_unit_labelling_for_neonatal_and_exchange() -> None:
    aa = hb.unit_label(hb.HbVariant.AA, hb.LabelPurpose.NEONATAL)
    assert aa.allowed and aa.sickle_negative is True
    assert aa.label_text == "sickle-negative (HbAA confirmed)"
    as_exchange = hb.unit_label(hb.HbVariant.AS, hb.LabelPurpose.EXCHANGE)
    assert not as_exchange.allowed and as_exchange.sickle_negative is False
    assert as_exchange.reason_codes == ("sickle_trait_present",)
    ac_neonatal = hb.unit_label(hb.HbVariant.AC, hb.LabelPurpose.NEONATAL)
    assert not ac_neonatal.allowed and ac_neonatal.sickle_negative is True
    assert ac_neonatal.reason_codes == ("variant_present",)
    as_general = hb.unit_label(hb.HbVariant.AS, hb.LabelPurpose.GENERAL)
    assert as_general.allowed and "not sickle-negative" in as_general.label_text
    untested = hb.unit_label(None, hb.LabelPurpose.INTRAUTERINE)
    assert not untested.allowed and untested.sickle_negative is None
    assert hb.unit_label(None, hb.LabelPurpose.GENERAL).allowed
    disease = hb.unit_label(hb.HbVariant.SC, hb.LabelPurpose.GENERAL)
    assert not disease.allowed and disease.reason_codes == ("variant_disease_unit",)

def record(variant: hb.HbVariant = hb.HbVariant.AS, peak: str = "39",
           a2: str = "2.5") -> hb.VariantRecord:
    return hb.VariantRecord("HB-1", "D-1", variant, date(2026, 12, 20),
                            hb.ConfirmationMethod.SECOND_SAMPLE_HPLC, indices(),
                            Fraction(a2), Fraction("0.5"), Fraction(peak), recorded_by="nurse-1")


def test_record_validation_and_pattern_consistency() -> None:
    stored = hb.validate_record(record(), today=date(2026, 12, 24))
    assert stored.mentzer_index == Fraction(12)
    refused("variant_pattern_mismatch", lambda: hb.validate_record(
        record(hb.HbVariant.AA, peak="39"), today=date(2026, 12, 24)))
    refused("variant_pattern_mismatch", lambda: hb.validate_record(
        record(hb.HbVariant.BETA_THAL_TRAIT, peak="0", a2="2.5"),
        today=date(2026, 12, 24)))  # beta trait without raised A2
    thal = hb.validate_record(record(hb.HbVariant.BETA_THAL_TRAIT, peak="0", a2="5.5"),
                              today=date(2026, 12, 24))
    assert thal.hba2_pct == Fraction(11, 2)
    refused("future_tested_on", lambda: hb.validate_record(
        record(), today=date(2026, 12, 19)))
    refused("implausible_variant", lambda: hb.validate_record(
        record(peak="140"), today=date(2026, 12, 24)))


def test_prevalence_exact_rates() -> None:
    counts = {hb.HbVariant.AA: 940, hb.HbVariant.AS: 40,
              hb.HbVariant.BETA_THAL_TRAIT: 15, hb.HbVariant.AC: 5}
    rates = hb.prevalence(counts, 1000)
    assert rates[0].variant is hb.HbVariant.AA
    sickle = next(rate for rate in rates if rate.variant is hb.HbVariant.AS)
    assert sickle.rate == Fraction(1, 25)
    assert sickle.percent == Fraction(4) and sickle.per_1000 == Fraction(40)
    assert sickle.one_in == Fraction(25)
    absent = next(rate for rate in rates if rate.variant is hb.HbVariant.EE)
    assert absent.rate == 0 and absent.one_in is None
    assert hb.carrier_rate(counts, 1000) == Fraction(60, 1000)
    # A third of a panel: exact, not 33.333...%.
    third = hb.prevalence({hb.HbVariant.AS: 1}, 3)
    assert third[0].percent == Fraction(100, 3)
    refused("no_screened_donors", lambda: hb.prevalence(counts, 0))
    refused("counts_exceed_screened", lambda: hb.prevalence(counts, 900))
    refused("negative_variant_count", lambda: hb.prevalence(
        {hb.HbVariant.AS: -1}, 10))


def test_hplc_ambiguous_and_raised_f_patterns() -> None:
    assert hplc(hba_pct="58", hbs_pct="39").variant_pct == Fraction(39)
    multiple = hb.interpret_hplc(hplc(hba_pct="40", hbs_pct="30", hbe_pct="27"))
    assert multiple.suggested is None
    assert multiple.reasons == ("multiple_variant_peaks",)
    raised_f = hb.interpret_hplc(hplc(hba_pct="92", hbf_pct="5.5"))
    assert raised_f.suggested is None
    assert raised_f.reasons == ("hbf_raised_without_variant",)
    thal_f = hb.interpret_hplc(hplc(hba_pct="90", hba2_pct="5.5", hbf_pct="4.5"))
    assert thal_f.suggested is hb.HbVariant.BETA_THAL_TRAIT
    assert thal_f.reasons == ("hba2_raised", "hbf_raised")
    # HbD has no disease mapping here; a dominant D peak is ambiguous,
    # as is an S peak too large for trait beside a majority HbA.
    dominant_d = hb.interpret_hplc(hplc(hba_pct="20", hbd_pct="77"))
    assert dominant_d.suggested is None
    big_s = hb.interpret_hplc(hplc(hba_pct="42", hbs_pct="55"))
    assert big_s.reasons == ("variant_peak_pattern_ambiguous",)
    ambiguous = hb.screen_donor(indices(), hplc=hplc(hba_pct="42", hbs_pct="55"))
    assert ambiguous.step is hb.ScreeningStep.CONFIRMATION_REQUIRED
    assert ambiguous.suggested is None
    assert ambiguous.next_tests == ("repeat_hplc", "globin_genotype")


def test_screening_indeterminate_mentzer_and_pattern_refusals() -> None:
    on_line = hb.screen_donor(indices(mcv="78"))  # 78/6 = exactly 13
    assert on_line.step is hb.ScreeningStep.HPLC_REQUIRED
    assert on_line.next_tests == ("hplc", "ferritin")
    refused("variant_pattern_mismatch", lambda: hb.validate_record(
        record(hb.HbVariant.SS, peak="30"), today=date(2026, 12, 24)))
    refused("variant_pattern_mismatch", lambda: hb.validate_record(
        record(hb.HbVariant.ALPHA_THAL_TRAIT, peak="0", a2="5.5"),
        today=date(2026, 12, 24)))
    refused("variant_pattern_mismatch", lambda: hb.validate_record(
        record(hb.HbVariant.AS, peak="60"), today=date(2026, 12, 24)))


def test_normal_hplc_and_indices_close_screening() -> None:
    closed = hb.screen_donor(indices(mcv="90", mch="30", rbc="5"), hplc=hplc())
    assert closed.step is hb.ScreeningStep.NO_FURTHER_ACTION
    assert closed.suggested is hb.HbVariant.AA and not closed.action_needed
