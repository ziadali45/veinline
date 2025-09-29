"""Rare blood domain: exact frequencies, profiles, frozen stock, requests."""

from dataclasses import replace
from datetime import date, datetime, timezone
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


_FROZEN_AT = datetime(2026, 12, 20, 10, tzinfo=timezone.utc)
_THAW_AT = datetime(2027, 1, 5, tzinfo=timezone.utc)


def _frozen(**overrides: object) -> rb.FrozenRareUnit:
    unit = rb.FrozenRareUnit(
        "FRZ-1", "D-9", rb.RarePhenotypeCode.JR_A_NEGATIVE, rb.BloodGroup.O_NEG,
        ("Jra", "K"), "SRC-1", 280, rb.GlycerolMethod.HIGH_GLYCEROL, Fraction(40),
        "FREEZER-1", Fraction(-80), rb.FrozenUnitStatus.FROZEN, _FROZEN_AT,
        date(2036, 12, 20), None, None, "tech-1")
    return replace(unit, **overrides)  # type: ignore[arg-type]


def test_frozen_unit_validation_and_expiry() -> None:
    unit = rb.validate_frozen_unit(_frozen())
    assert unit.negative_antigens == ("K", "Jra") and unit.definition.label == "Jr(a-)"
    assert not unit.is_expired(date(2036, 12, 20)) and unit.is_expired(date(2036, 12, 21))
    assert unit.remaining_frozen_days(date(2026, 12, 20)) == 3653
    assert rb.derive_frozen_expiry(
        datetime(2028, 2, 29, tzinfo=timezone.utc)) == date(2038, 2, 28)
    low = rb.GlycerolMethod.LOW_GLYCEROL
    assert (low.nominal_pct, low.max_storage_celsius) == (Fraction(20), Fraction(-120))
    assert rb.WashMethod.AUTOMATED_CLOSED.post_thaw_hours == 336
    assert rb.WashMethod.MANUAL_OPEN.post_thaw_hours == 24
    thawed = rb.validate_frozen_unit(_frozen(
        status=rb.FrozenUnitStatus.THAWED, thawed_at=_THAW_AT,
        post_thaw_expires_at=datetime(2027, 1, 19, tzinfo=timezone.utc)))
    assert thawed.status is rb.FrozenUnitStatus.THAWED
    rb.validate_frozen_unit(_frozen(status=rb.FrozenUnitStatus.DISCARDED))


@pytest.mark.parametrize(("overrides", "code"), [
    ({"volume_ml": 99}, "volume_ml_out_of_range"),
    ({"glycerol_pct": Fraction(34)}, "implausible_glycerol_pct"),
    ({"glycerol_pct": 40.0}, "glycerol_pct_not_exact"),
    ({"storage_celsius": Fraction(-60)}, "implausible_storage_celsius"),
    ({"frozen_expires_on": date(2036, 12, 21)}, "implausible_frozen_expiry"),
    ({"frozen_expires_on": date(2026, 12, 20)}, "implausible_frozen_expiry"),
    ({"thawed_at": _THAW_AT}, "thaw_timestamps_on_frozen_unit"),
    ({"status": rb.FrozenUnitStatus.THAWED}, "thawed_without_timestamps"),
    ({"status": rb.FrozenUnitStatus.THAWED, "thawed_at": _THAW_AT,
      "post_thaw_expires_at": _THAW_AT}, "post_thaw_expiry_order"),
    ({"glycerolised_at": datetime(2026, 12, 20)}, "naive_datetime")])
def test_frozen_unit_refusals(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: rb.validate_frozen_unit(_frozen(**overrides)))


def test_rare_unit_event_validation() -> None:
    event = rb.RareUnitEvent(
        "EV-1", "FRZ-1", rb.RareUnitEventKind.GLYCEROLISATION, "high_glycerol",
        _FROZEN_AT, Fraction(40), 280, 300, "tech-1")
    assert rb.validate_event(event).method == "high_glycerol"
    wash = replace(event, event_id="EV-2", method="manual_open", occurred_at=_THAW_AT,
                   kind=rb.RareUnitEventKind.DEGLYCEROLISATION,
                   glycerol_pct=Fraction(1, 2), pre_volume_ml=300, post_volume_ml=260)
    assert rb.validate_event(wash).glycerol_pct == Fraction(1, 2)
    refused("bad_rare_unit_method",
            lambda: rb.validate_event(replace(event, method="manual_open")))
    refused("pre_volume_ml_out_of_range",
            lambda: rb.validate_event(replace(event, pre_volume_ml=10)))
