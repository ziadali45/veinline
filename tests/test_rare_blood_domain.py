"""Rare blood domain: exact frequencies, profiles, frozen stock, requests."""

from datetime import date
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


def _registration(**overrides: object) -> rb.RareDonorRegistration:
    fields: dict[str, object] = {
        "donor_id": " D-9 ", "phenotype_code": rb.RarePhenotypeCode.JR_A_NEGATIVE,
        "negative_antigens": ("K", "Jra"), "country_code": " eg ",
        "centre": " Cairo centre ", "status": rb.RegistryStatus.ACTIVE,
        "consent_contact": True, "consent_international": True,
        "registered_on": date(2026, 12, 20), "actor": " nurse-1 ",
        "notes": " panel donor "}
    fields.update(overrides)
    return rb.RareDonorRegistration(**fields)  # type: ignore[arg-type]


def test_registration_normalises_and_contactable() -> None:
    entry = rb.validate_registration(_registration(), today=date(2026, 12, 24))
    assert (entry.donor_id, entry.country_code, entry.centre) == (
        "D-9", "EG", "Cairo centre")
    assert entry.negative_antigens == ("K", "Jra")
    assert entry.definition.label == "Jr(a-)" and entry.contactable
    paused = rb.validate_registration(
        _registration(status=rb.RegistryStatus.PAUSED), today=date(2026, 12, 24))
    assert not paused.contactable
    assert rb.extra_negative_count(entry.negative_antigens, ("Jra",)) == 1
    assert rb.validate_country_code("gb", "requesting_country") == "GB"


@pytest.mark.parametrize(("overrides", "code"), [
    ({"registered_on": date(2026, 12, 25)}, "future_registered_on"),
    ({"consent_contact": False}, "international_without_contact_consent"),
    ({"consent_contact": False, "consent_international": False},
     "active_without_contact_consent"),
    ({"status": rb.RegistryStatus.WITHDRAWN}, "withdrawn_with_consent"),
    ({"country_code": "EGY"}, "bad_country_code"),
    ({"country_code": "E1"}, "bad_country_code"),
    ({"negative_antigens": ("K",)}, "missing_definition_antigens"),
    ({"donor_id": "D 9"}, "invalid_donor_id"),
    ({"centre": " "}, "blank_centre"),
    ({"actor": " "}, "blank_actor")])
def test_registration_refusals(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: rb.validate_registration(
        _registration(**overrides), today=date(2026, 12, 24)))
