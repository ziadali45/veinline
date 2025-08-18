"""Haemoglobin domain: exact indices, Mentzer line, variant classes."""

from fractions import Fraction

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


