"""Haemoglobin domain: exact indices, Mentzer line, variant classes."""

from fractions import Fraction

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
