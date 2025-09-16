"""Exact red-cell exchange arithmetic: Nadler, FCR, HbS projection."""

from __future__ import annotations

from fractions import Fraction

from conftest import refused
from veinline import exchange as ex
from veinline.donors import Sex


def test_nadler_male_exact() -> None:
    # 0.3669*1.75^3 + 0.03219*70 + 0.6041 = 4.8237546875 litres.
    assert ex.nadler_blood_volume_ml(Sex.MALE, 175, 70_000) == Fraction(3_087_203, 640)


def test_nadler_female_exact() -> None:
    # 0.3561*1.65^3 + 0.03308*60 + 0.1833 litres, in millilitres.
    assert ex.nadler_blood_volume_ml(Sex.FEMALE, 165, 60_000) == Fraction(301_419_657, 80_000)


def test_nadler_refuses_unspecified_sex_and_out_of_range_body() -> None:
    refused("nadler_sex_required",
            lambda: ex.nadler_blood_volume_ml(Sex.UNSPECIFIED, 175, 70_000))
    refused("height_cm_out_of_range", lambda: ex.nadler_blood_volume_ml(Sex.MALE, 119, 70_000))
    refused("weight_grams_out_of_range",
            lambda: ex.nadler_blood_volume_ml(Sex.MALE, 175, 29_999))


def test_fraction_remaining_exact_and_projection_inverts_it() -> None:
    remaining = ex.fraction_remaining(Fraction(85, 100), Fraction(30, 100),
                                      Fraction(25, 100), Fraction(30, 100))
    # (30/85) * (30/25) = 36/85: raising haematocrit dilutes HbS.
    assert remaining == Fraction(36, 85)
    projected = ex.projected_hbs(Fraction(85, 100), remaining,
                                 Fraction(25, 100), Fraction(30, 100))
    assert projected == Fraction(3, 10)


def test_fraction_remaining_at_same_haematocrit_is_hbs_ratio() -> None:
    remaining = ex.fraction_remaining(Fraction(9, 10), Fraction(3, 10),
                                      Fraction(27, 100), Fraction(27, 100))
    assert remaining == Fraction(1, 3)


def test_fraction_remaining_refuses_targets_needing_no_exchange() -> None:
    refused("fraction_remaining_not_below_one",
            lambda: ex.fraction_remaining(Fraction(40, 100), Fraction(39, 100),
                                          Fraction(25, 100), Fraction(30, 100)))


def test_parsers_are_exact() -> None:
    assert ex.parse_hbs_percent("82.5", "initial_hbs") == Fraction(33, 40)
    assert ex.parse_haematocrit("0.27", "initial_haematocrit") == Fraction(27, 100)
    assert ex.parse_exchange_weight_kg("70.5") == 70_500
    assert ex.parse_antibody_antigens("K,C") == ("C", "K")
    assert ex.parse_antibody_antigens(None) == ()
    refused("bad_initial_hbs", lambda: ex.parse_hbs_percent("high", "initial_hbs"))
    refused("initial_hbs_out_of_range", lambda: ex.parse_hbs_percent("101", "initial_hbs"))
    refused("unknown_antigen", lambda: ex.parse_antibody_antigens("Zz"))


def test_match_levels_name_their_antigens() -> None:
    assert ex.MatchLevel.RH_KELL.antigens == ("C", "c", "E", "e", "K")
    assert ex.MatchLevel.EXTENDED.antigens[-4:] == ("Jka", "Jkb", "S", "s")
    assert len(ex.MatchLevel.EXTENDED.antigens) == 11
