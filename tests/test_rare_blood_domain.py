"""Rare blood domain: exact frequencies, profiles, frozen stock, requests."""

from fractions import Fraction

import pytest

from conftest import refused
from veinline import rare_blood as rb


def test_catalogue_frequencies_are_exact_and_rare() -> None:
    rh_null = rb.definition_for(rb.RarePhenotypeCode.RH_NULL)
    assert rh_null.frequency == Fraction(1, 6_000_000)
    assert rh_null.percent == Fraction(1, 60_000)
    assert rh_null.per_million == Fraction(1, 6)
    assert rh_null.one_in == Fraction(6_000_000)
    assert rh_null.donors_to_screen_for_one() == Fraction(6_000_000)
    assert rh_null.expected_in(12_000_000) == Fraction(2)
    assert rh_null.negative_antigens == ("D", "C", "c", "E", "e")
    bombay = rb.definition_for(rb.RarePhenotypeCode.BOMBAY)
    assert (bombay.frequency, bombay.antibody) == (Fraction(1, 10_000), "anti-H")
    jr = rb.definition_for(rb.RarePhenotypeCode.JR_A_NEGATIVE)
    assert (jr.label, jr.negative_antigens) == ("Jr(a-)", ("Jra",))
    assert {item.code for item in rb.RARE_PHENOTYPES} == set(rb.RarePhenotypeCode)
    assert all(item.frequency <= rb.RARE_FREQUENCY_CEILING
               for item in rb.RARE_PHENOTYPES)
    assert all(set(item.negative_antigens) <= rb.RARE_ANTIGENS
               for item in rb.RARE_PHENOTYPES)
    refused("donors_screened_out_of_range",
            lambda: rh_null.expected_in(-1))


@pytest.mark.parametrize(("frequency", "tier"), [
    (Fraction(1, 100_000), "ultra_rare"), (Fraction(1, 99_999), "very_rare"),
    (Fraction(1, 10_000), "very_rare"), (Fraction(1, 9_999), "rare"),
    (Fraction(1, 1_000), "rare"), (Fraction(1, 999), "not_rare")])
def test_frequency_tier_boundaries(frequency: Fraction, tier: str) -> None:
    assert rb.frequency_tier(frequency) == tier


@pytest.mark.parametrize("bad", [Fraction(0), Fraction(-1, 10), Fraction(3, 2)])
def test_frequency_tier_refuses_non_shares(bad: Fraction) -> None:
    refused("bad_rare_frequency", lambda: rb.frequency_tier(bad))


def test_antigen_profile_normalisation_and_matching() -> None:
    assert rb.normalise_rare_antigens(("Jra", " K ", "c")) == ("c", "K", "Jra")
    assert rb.normalise_rare_antigens(()) == ()
    refused("unknown_rare_antigen",
            lambda: rb.normalise_rare_antigens(("Xga",)))
    refused("duplicate_rare_antigen",
            lambda: rb.normalise_rare_antigens(("K", "K")))
    assert rb.matches_antigen_profile(("Jra", "K"), ("K", "Jra"))
    assert not rb.matches_antigen_profile(("Jra",), ("K", "Jra"))
    assert rb.matches_antigen_profile(("Vel",), ())
    ordered = rb.require_definition_antigens(
        rb.RarePhenotypeCode.RH_NULL, ("e", "D", "K", "C", "c", "E"))
    assert ordered == ("D", "C", "c", "E", "e", "K")
    refused("missing_definition_antigens", lambda: rb.require_definition_antigens(
        rb.RarePhenotypeCode.BOMBAY, ("H", "K")))
