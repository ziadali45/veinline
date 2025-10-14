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
    base = rb.RareDonorRegistration(
        " D-9 ", rb.RarePhenotypeCode.JR_A_NEGATIVE, ("K", "Jra"), " eg ",
        " Cairo centre ", rb.RegistryStatus.ACTIVE, True, True,
        date(2026, 12, 20), " nurse-1 ", notes=" panel donor ")
    return replace(base, **overrides)  # type: ignore[arg-type]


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
    frozen_base = rb.FrozenRareUnit(
        "FRZ-1", "D-9", rb.RarePhenotypeCode.JR_A_NEGATIVE, rb.BloodGroup.O_NEG,
        ("Jra", "K"), "SRC-1", 280, rb.GlycerolMethod.HIGH_GLYCEROL, Fraction(40),
        "FREEZER-1", Fraction(-80), rb.FrozenUnitStatus.FROZEN, _FROZEN_AT,
        date(2036, 12, 20), None, None, "tech-1")
    return replace(frozen_base, **overrides)  # type: ignore[arg-type]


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


_ASSESS_DEFAULTS: dict[str, object] = {
    "wash_method": rb.WashMethod.AUTOMATED_CLOSED, "thawed_at": _THAW_AT,
    "pre_freeze_rbc_ml": 210, "recovered_rbc_ml": 182,
    "haematocrit_pct": Fraction(45), "haemolysis_pct": Fraction(1, 2),
    "residual_glycerol_pct": Fraction(1, 4)}


def _assess(**overrides: object) -> rb.ThawWashAssessment:
    return rb.assess_thaw_wash(**{**_ASSESS_DEFAULTS, **overrides})  # type: ignore[arg-type]


def test_thaw_wash_exact_recovery_and_expiry() -> None:
    assessed = _assess()
    assert assessed.recovery_pct == Fraction(260, 3)  # 182/210, exact
    assert assessed.passed and assessed.reason_codes == ()
    assert assessed.expires_at == datetime(2027, 1, 19, tzinfo=timezone.utc)
    manual = _assess(wash_method=rb.WashMethod.MANUAL_OPEN)
    assert manual.expires_at == datetime(2027, 1, 6, tzinfo=timezone.utc)
    on_floor = _assess(pre_freeze_rbc_ml=200, recovered_rbc_ml=160)
    assert on_floor.recovery_pct == Fraction(80) and on_floor.passed


@pytest.mark.parametrize(("overrides", "reason"), [
    ({"recovered_rbc_ml": 167}, "recovery_below_80"),
    ({"haemolysis_pct": Fraction(1)}, "haemolysis_at_or_above_1"),
    ({"haematocrit_pct": Fraction(34)}, "haematocrit_outside_35_65"),
    ({"haematocrit_pct": Fraction(66)}, "haematocrit_outside_35_65"),
    ({"residual_glycerol_pct": Fraction(3, 2)}, "residual_glycerol_above_1")])
def test_thaw_wash_each_limit_fails(overrides: dict[str, object], reason: str) -> None:
    assessed = _assess(**overrides)
    assert not assessed.passed and assessed.reason_codes == (reason,)


def test_thaw_wash_all_limits_report_together() -> None:
    assessed = _assess(recovered_rbc_ml=100, haemolysis_pct=Fraction(2),
                       haematocrit_pct=Fraction(20),
                       residual_glycerol_pct=Fraction(2))
    assert assessed.reason_codes == (
        "recovery_below_80", "haemolysis_at_or_above_1",
        "haematocrit_outside_35_65", "residual_glycerol_above_1")


@pytest.mark.parametrize(("overrides", "code"), [
    ({"recovered_rbc_ml": 211}, "recovery_over_100"),
    ({"pre_freeze_rbc_ml": 49}, "pre_freeze_rbc_ml_out_of_range"),
    ({"haemolysis_pct": Fraction(101)}, "implausible_haemolysis_pct"),
    ({"haematocrit_pct": 45.0}, "haematocrit_pct_not_exact"),
    ({"thawed_at": datetime(2027, 1, 5)}, "naive_datetime")])
def test_thaw_wash_unusable_inputs(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: _assess(**overrides))


def test_build_and_validate_thaw_check() -> None:
    check = rb.build_thaw_check(
        "CHK-1", "FRZ-1", wash_method=rb.WashMethod.MANUAL_OPEN, thawed_at=_THAW_AT,
        pre_freeze_rbc_ml=210, recovered_rbc_ml=182, haematocrit_pct=Fraction(45),
        haemolysis_pct=Fraction(1, 2), residual_glycerol_pct=Fraction(1, 4),
        actor="tech-1", notes=" washed ")
    assert check.passed and check.recovery_pct == Fraction(260, 3)
    assert check.notes == "washed"
    refused("thaw_check_verdict_mismatch",
            lambda: rb.validate_thaw_check(replace(check, passed=False)))
    refused("thaw_check_verdict_mismatch", lambda: rb.validate_thaw_check(
        replace(check, recovery_pct=Fraction(87))))


def _request(**overrides: object) -> rb.InternationalRareRequest:
    request_base = rb.InternationalRareRequest(
        "REQ-1", rb.RarePhenotypeCode.BOMBAY, ("K", "H", "A", "B"),
        rb.BloodGroup.O_NEG, 2, "gb", "London centre", "PAT-7",
        rb.RequestUrgency.URGENT, rb.RequestStatus.SUBMITTED, _FROZEN_AT,
        datetime(2026, 12, 23, 10, tzinfo=timezone.utc), None, None, "coord-1")
    return replace(request_base, **overrides)  # type: ignore[arg-type]


def test_request_validation_lead_time_and_target() -> None:
    request = rb.validate_request(_request())
    assert request.required_antigens == ("K", "H", "A", "B")
    assert request.requesting_country == "GB"
    assert request.definition.label == "Bombay (Oh)"
    assert request.lead_time_hours(_FROZEN_AT) == Fraction(72)
    assert request.within_target() and request.status.is_open
    routine = _request(urgency=rb.RequestUrgency.ROUTINE,
                       needed_by=datetime(2027, 1, 10, tzinfo=timezone.utc))
    assert rb.RequestUrgency.ROUTINE.target_hours == 336
    assert rb.RequestUrgency.EMERGENCY.target_hours == 24
    assert not routine.within_target()
    assert not rb.RequestStatus.FULFILLED.is_open
    overdue = _request(needed_by=datetime(2026, 12, 21, tzinfo=timezone.utc))
    assert overdue.lead_time_hours(
        datetime(2026, 12, 22, tzinfo=timezone.utc)) == Fraction(-24)


@pytest.mark.parametrize(("current", "target", "refusal"), [
    (rb.RequestStatus.SUBMITTED, rb.RequestStatus.SEARCHING, None),
    (rb.RequestStatus.SEARCHING, rb.RequestStatus.MATCHED, None),
    (rb.RequestStatus.MATCHED, rb.RequestStatus.SHIPPED, None),
    (rb.RequestStatus.SHIPPED, rb.RequestStatus.FULFILLED, None),
    (rb.RequestStatus.SUBMITTED, rb.RequestStatus.SHIPPED,
     "rare_request_transition_forbidden"),
    (rb.RequestStatus.FULFILLED, rb.RequestStatus.SEARCHING,
     "rare_request_transition_forbidden"),
    (rb.RequestStatus.SEARCHING, rb.RequestStatus.SEARCHING,
     "rare_request_status_unchanged")])
def test_request_transitions(current: rb.RequestStatus, target: rb.RequestStatus,
                             refusal: str | None) -> None:
    assert rb.request_transition_refusal(current, target) == refusal


@pytest.mark.parametrize(("overrides", "code"), [
    ({"units_needed": 0}, "units_needed_out_of_range"),
    ({"needed_by": _FROZEN_AT}, "needed_by_not_future"),
    ({"status": rb.RequestStatus.MATCHED}, "matched_without_match"),
    ({"status": rb.RequestStatus.SHIPPED, "matched_donor_id": "D-9"},
     "shipped_without_unit"),
    ({"requesting_country": "GBR"}, "bad_requesting_country"),
    ({"required_antigens": ("H",)}, "missing_definition_antigens")])
def test_request_refusals(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: rb.validate_request(_request(**overrides)))


@pytest.mark.parametrize(("frozen", "donors", "cover", "recommendation"), [
    (3, 0, (2, 0, 0), "frozen_stock"), (1, 1, (1, 1, 0), "donor_recall"),
    (0, 2, (0, 2, 0), "donor_recall"), (1, 0, (1, 0, 1),
                                        "international_escalation"),
    (0, 0, (0, 0, 2), "international_escalation")])
def test_fulfilment_cover_order(frozen: int, donors: int,
                                cover: tuple[int, int, int],
                                recommendation: str) -> None:
    assessed = rb.assess_fulfilment(_request(), frozen_available=frozen,
                                    active_donors=donors)
    assert (assessed.frozen_cover, assessed.donor_cover,
            assessed.shortfall) == cover
    assert assessed.recommendation == recommendation
    assert assessed.can_fulfil_locally is (cover[2] == 0)
    refused("frozen_available_out_of_range", lambda: rb.assess_fulfilment(
        _request(), frozen_available=-1, active_donors=0))


def test_shipped_unit_may_carry_thaw_timestamps() -> None:
    shipped = rb.validate_frozen_unit(_frozen(
        status=rb.FrozenUnitStatus.SHIPPED, thawed_at=_THAW_AT,
        post_thaw_expires_at=datetime(2027, 1, 19, tzinfo=timezone.utc)))
    assert shipped.status is rb.FrozenUnitStatus.SHIPPED
