"""Rare blood store: audited registry, search, frozen stock, requests."""

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

import pytest

from conftest import ACTOR, TODAY, make_donor, refused
from veinline import rare_blood as rb
from veinline.blood import BloodGroup
from veinline.rare_blood_store import RareBloodStore
from veinline.store import Store

FROZEN_AT = datetime(2026, 12, 20, 10, tzinfo=timezone.utc)
THAW_AT = datetime(2027, 1, 5, tzinfo=timezone.utc)


def registration(donor_id: str = "D-1", **overrides: object) -> rb.RareDonorRegistration:
    entry = rb.RareDonorRegistration(
        donor_id, rb.RarePhenotypeCode.JR_A_NEGATIVE, ("Jra", "K", "Fya"), "EG",
        "Cairo centre", rb.RegistryStatus.ACTIVE, True, True, date(2026, 12, 20),
        ACTOR)
    return replace(entry, **overrides)  # type: ignore[arg-type]


def seed_rare_donor(store: Store, donor_id: str = "D-1",
                    group: BloodGroup = BloodGroup.O_NEG,
                    **overrides: object) -> rb.RareDonorRegistration:
    store.add_donor(make_donor(donor_id, group), actor=ACTOR, today=TODAY)
    return RareBloodStore(store).register_donor(
        registration(donor_id, **overrides), actor=ACTOR, today=TODAY)


@pytest.fixture()
def rare(store: Store) -> RareBloodStore:
    return RareBloodStore(store)


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_rare_donor(store)
    return store


@pytest.fixture()
def frozen_seeded(seeded: Store) -> Store:
    freeze(seeded)
    return seeded


def test_register_donor_audited_and_duplicate_refused(
        store: Store, rare: RareBloodStore) -> None:
    stored = seed_rare_donor(store)
    assert stored.actor == ACTOR and stored.negative_antigens == ("K", "Fya", "Jra")
    assert rare.get_registration("D-1") == stored
    assert rare.find_registration("D-1") == stored
    assert rare.find_registration("D-404") is None
    refused("rare_donor_not_found", lambda: rare.get_registration("D-404"))
    refused("duplicate_rare_donor_registration",
            lambda: rare.register_donor(registration(), actor=ACTOR, today=TODAY))
    refused("donor_not_found", lambda: rare.register_donor(
        registration("D-404"), actor=ACTOR, today=TODAY))
    refused("blank_actor", lambda: rare.register_donor(
        registration("D-2"), actor=" ", today=TODAY))
    rows = store.query("SELECT action, entity_type, entity_id FROM audit_log"
                       " WHERE action = 'rare_donor.registered'")
    assert [(row["entity_type"], row["entity_id"]) for row in rows] == [
        ("rare_donor", "D-1")]
    listed = rare.list_registrations(phenotype_code=rb.RarePhenotypeCode.JR_A_NEGATIVE)
    assert [entry.donor_id for entry in listed] == ["D-1"]
    assert rare.list_registrations(status=rb.RegistryStatus.PAUSED) == ()


def test_search_profile_ranks_and_filters(store: Store, rare: RareBloodStore) -> None:
    seed_rare_donor(store, "D-1", BloodGroup.O_NEG)
    seed_rare_donor(store, "D-2", BloodGroup.A_NEG,
                    negative_antigens=("Jra", "K"))
    seed_rare_donor(store, "D-3", BloodGroup.O_NEG,
                    status=rb.RegistryStatus.PAUSED)
    result = rare.search_profile(("Jra", "K"), on=TODAY)
    assert [hit.registration.donor_id for hit in result.donors] == ["D-1", "D-2"]
    assert result.donors[0].extra_negatives == 1 and result.found
    assert result.frozen_units == ()
    # A+ patient: O- and A- both compatible, breadth ranks D-1 first.
    for_patient = rare.search_profile(
        ("Jra",), patient_group=BloodGroup.A_POS, on=TODAY)
    assert [hit.registration.donor_id for hit in for_patient.donors] == ["D-1", "D-2"]
    # O- patient: only O- donors, exact group first.
    exact = rare.search_profile(("Jra",), patient_group=BloodGroup.O_NEG, on=TODAY)
    assert [hit.registration.donor_id for hit in exact.donors] == ["D-1"]
    with_inactive = rare.search_profile(("Jra",), on=TODAY, include_inactive=True)
    assert {hit.registration.donor_id for hit in with_inactive.donors} == {
        "D-1", "D-2", "D-3"}
    paused_hit = next(hit for hit in with_inactive.donors
                      if hit.registration.donor_id == "D-3")
    assert not paused_hit.active
    by_phenotype = rare.search_profile(
        (), phenotype_code=rb.RarePhenotypeCode.BOMBAY, on=TODAY)
    assert not by_phenotype.found and by_phenotype.donors == ()
    refused("unknown_rare_antigen",
            lambda: rare.search_profile(("Xga",), on=TODAY))
    refused("bad_page", lambda: rare.search_profile(("Jra",), on=TODAY, limit=0))


def frozen_unit(**overrides: object) -> rb.FrozenRareUnit:
    unit_base = rb.FrozenRareUnit(
        "FRZ-1", "D-1", rb.RarePhenotypeCode.JR_A_NEGATIVE, BloodGroup.O_NEG,
        ("Jra", "K"), "SRC-1", 280, rb.GlycerolMethod.HIGH_GLYCEROL, Fraction(40),
        "FREEZER-1", Fraction(-80), rb.FrozenUnitStatus.FROZEN, FROZEN_AT,
        date(2036, 12, 20), None, None, ACTOR)
    return replace(unit_base, **overrides)  # type: ignore[arg-type]


def freeze(store: Store, **overrides: object) -> rb.FrozenRareUnit:
    return RareBloodStore(store).freeze_unit(
        frozen_unit(**overrides), event_id="EV-1", pre_volume_ml=280,
        post_volume_ml=300, actor=ACTOR)


def thaw(store: Store, **overrides: object) -> object:
    fields: dict[str, object] = {
        "check_id": "CHK-1", "event_id": "EV-2",
        "wash_method": rb.WashMethod.AUTOMATED_CLOSED, "thawed_at": THAW_AT,
        "pre_freeze_rbc_ml": 210, "recovered_rbc_ml": 182,
        "haematocrit_pct": Fraction(45), "haemolysis_pct": Fraction(1, 2),
        "residual_glycerol_pct": Fraction(1, 4), "pre_volume_ml": 300,
        "post_volume_ml": 260, "actor": ACTOR}
    fields.update(overrides)
    return RareBloodStore(store).thaw_unit("FRZ-1", **fields)  # type: ignore[arg-type]


def test_freeze_then_thaw_pass_releases_unit(seeded: Store, rare: RareBloodStore) -> None:
    stored = freeze(seeded)
    assert rare.get_frozen_unit("FRZ-1") == stored
    assert [unit.frozen_unit_id for unit in rare.list_frozen_units(
        status=rb.FrozenUnitStatus.FROZEN)] == ["FRZ-1"]
    found = rare.search_profile(("Jra",), patient_group=BloodGroup.A_POS, on=TODAY)
    assert [unit.frozen_unit_id for unit in found.frozen_units] == ["FRZ-1"]
    result = thaw(seeded)
    assert result.check.recovery_pct == Fraction(260, 3)  # type: ignore[attr-defined]
    assert result.unit.status is rb.FrozenUnitStatus.THAWED  # type: ignore[attr-defined]
    assert result.unit.post_thaw_expires_at == datetime(  # type: ignore[attr-defined]
        2027, 1, 19, tzinfo=timezone.utc)
    assert [event.kind for event in rare.list_events("FRZ-1")] == [
        rb.RareUnitEventKind.GLYCEROLISATION,
        rb.RareUnitEventKind.DEGLYCEROLISATION]
    assert [check.check_id for check in rare.list_checks("FRZ-1")] == ["CHK-1"]
    refused("frozen_unit_not_frozen", lambda: thaw(
        seeded, check_id="CHK-2", event_id="EV-3"))
    actions = [row["action"] for row in seeded.query(
        "SELECT action FROM audit_log WHERE entity_id = 'FRZ-1' ORDER BY audit_id")]
    assert actions == ["frozen_rare_unit.frozen", "frozen_rare_unit.thawed"]


def test_thaw_failure_discards_unit(frozen_seeded: Store, rare: RareBloodStore) -> None:
    result = thaw(frozen_seeded, recovered_rbc_ml=100, haemolysis_pct=Fraction(2))
    assert not result.check.passed  # type: ignore[attr-defined]
    assert result.unit.status is rb.FrozenUnitStatus.DISCARDED  # type: ignore[attr-defined]
    assert rare.search_profile(
        ("Jra",), on=TODAY).frozen_units == ()


def test_freeze_guards(seeded: Store, rare: RareBloodStore) -> None:
    refused("phenotype_mismatch", lambda: freeze(
        seeded, phenotype_code=rb.RarePhenotypeCode.BOMBAY,
        negative_antigens=("H", "A", "B")))
    refused("blood_group_mismatch",
            lambda: freeze(seeded, blood_group=BloodGroup.A_NEG))
    refused("unit_profile_exceeds_registration", lambda: freeze(
        seeded, negative_antigens=("Jra", "Vel")))
    refused("freeze_status_not_frozen", lambda: freeze(
        seeded, status=rb.FrozenUnitStatus.DISCARDED))
    freeze(seeded)
    refused("duplicate_frozen_rare_unit", lambda: rare.freeze_unit(
        frozen_unit(source_unit_id="SRC-2"), event_id="EV-9", pre_volume_ml=280,
        post_volume_ml=300, actor=ACTOR))
    refused("duplicate_source_unit", lambda: rare.freeze_unit(
        frozen_unit(frozen_unit_id="FRZ-2"), event_id="EV-9", pre_volume_ml=280,
        post_volume_ml=300, actor=ACTOR))
    refused("frozen_rare_unit_not_found", lambda: rare.get_frozen_unit("FRZ-404"))
    refused("thaw_before_glycerolisation",
            lambda: thaw(seeded, thawed_at=FROZEN_AT))


def test_thaw_expired_frozen_unit_refused(seeded: Store) -> None:
    freeze(seeded, frozen_expires_on=date(2027, 1, 4))
    refused("frozen_unit_expired", lambda: thaw(seeded))


def rare_request(**overrides: object) -> rb.InternationalRareRequest:
    stored_request = rb.InternationalRareRequest(
        "REQ-1", rb.RarePhenotypeCode.JR_A_NEGATIVE, ("Jra", "K"),
        BloodGroup.A_POS, 1, "GB", "London centre", "PAT-7",
        rb.RequestUrgency.URGENT, rb.RequestStatus.SUBMITTED, FROZEN_AT,
        datetime(2026, 12, 23, 10, tzinfo=timezone.utc), None, None, ACTOR)
    return replace(stored_request, **overrides)  # type: ignore[arg-type]


def test_international_request_workflow(
        frozen_seeded: Store, rare: RareBloodStore) -> None:
    created = rare.create_request(rare_request(), actor=ACTOR)
    assert created.status is rb.RequestStatus.SUBMITTED
    assessed = rare.request_assessment(created, on=TODAY)
    assert assessed.recommendation == "frozen_stock"
    assert assessed.frozen_available == 1 and assessed.active_donors == 1
    refused("rare_request_transition_forbidden", lambda: rare.advance_request(
        "REQ-1", rb.RequestStatus.SHIPPED, actor=ACTOR))
    searching = rare.advance_request("REQ-1", rb.RequestStatus.SEARCHING,
                                     actor=ACTOR)
    assert searching.status is rb.RequestStatus.SEARCHING
    matched = rare.advance_request(
        "REQ-1", rb.RequestStatus.MATCHED, actor=ACTOR,
        matched_frozen_unit_id="FRZ-1", matched_donor_id="D-1")
    assert matched.matched_frozen_unit_id == "FRZ-1"
    shipped = rare.advance_request("REQ-1", rb.RequestStatus.SHIPPED, actor=ACTOR)
    assert shipped.status is rb.RequestStatus.SHIPPED
    assert rare.get_frozen_unit("FRZ-1").status is rb.FrozenUnitStatus.SHIPPED
    fulfilled = rare.advance_request("REQ-1", rb.RequestStatus.FULFILLED,
                                     actor=ACTOR)
    assert fulfilled.status is rb.RequestStatus.FULFILLED
    assert rare.get_request("REQ-1") == fulfilled
    assert [item.request_id for item in rare.list_requests(
        status=rb.RequestStatus.FULFILLED)] == ["REQ-1"]
    refused("duplicate_rare_request",
            lambda: rare.create_request(rare_request(), actor=ACTOR))
    refused("request_must_start_submitted", lambda: rare.create_request(
        rare_request(request_id="REQ-2", status=rb.RequestStatus.SEARCHING),
        actor=ACTOR))
    refused("rare_request_not_found", lambda: rare.get_request("REQ-404"))


def test_request_match_guards(frozen_seeded: Store, rare: RareBloodStore) -> None:
    rare.create_request(rare_request(), actor=ACTOR)
    rare.advance_request("REQ-1", rb.RequestStatus.SEARCHING, actor=ACTOR)
    refused("matched_donor_mismatch", lambda: rare.advance_request(
        "REQ-1", rb.RequestStatus.MATCHED, actor=ACTOR, matched_donor_id="D-404"))
    refused("frozen_rare_unit_not_found", lambda: rare.advance_request(
        "REQ-1", rb.RequestStatus.MATCHED, actor=ACTOR,
        matched_frozen_unit_id="FRZ-404"))
    rare.advance_request("REQ-1", rb.RequestStatus.MATCHED, actor=ACTOR,
                         matched_frozen_unit_id="FRZ-1")
    rare.create_request(rare_request(request_id="REQ-2"), actor=ACTOR)
    rare.advance_request("REQ-2", rb.RequestStatus.SEARCHING, actor=ACTOR)
    refused("frozen_unit_already_matched", lambda: rare.advance_request(
        "REQ-2", rb.RequestStatus.MATCHED, actor=ACTOR,
        matched_frozen_unit_id="FRZ-1"))
    # A Bombay request cannot match a Jr(a-) unit.
    rare.create_request(rare_request(
        request_id="REQ-3", phenotype_code=rb.RarePhenotypeCode.BOMBAY,
        required_antigens=("H", "A", "B")), actor=ACTOR)
    rare.advance_request("REQ-3", rb.RequestStatus.SEARCHING, actor=ACTOR)
    refused("matched_unit_mismatch", lambda: rare.advance_request(
        "REQ-3", rb.RequestStatus.MATCHED, actor=ACTOR,
        matched_frozen_unit_id="FRZ-1"))


def test_registry_summary_exact_rates(store: Store, rare: RareBloodStore) -> None:
    empty = rare.registry_summary(on=TODAY)
    assert empty.registered_donors == 0 and empty.thaw_pass_rate is None
    assert empty.mean_recovery_pct is None and not empty.action_needed
    assert len(empty.by_phenotype) == len(rb.RARE_PHENOTYPES)
    seed_rare_donor(store)
    seed_rare_donor(store, "D-2", BloodGroup.A_NEG, consent_international=False)
    freeze(store)
    thaw(store)
    summary = rare.registry_summary(on=TODAY)
    assert (summary.registered_donors, summary.active_donors) == (2, 2)
    assert summary.international_consent_donors == 1
    jr = next(item for item in summary.by_phenotype
              if item.code is rb.RarePhenotypeCode.JR_A_NEGATIVE)
    assert (jr.donors, jr.frozen_units) == (2, 0)  # unit thawed, not frozen
    assert (summary.frozen_units, summary.thawed_units) == (0, 1)
    assert summary.thaw_checks == 1
    assert summary.thaw_pass_rate == Fraction(1)
    assert summary.mean_recovery_pct == Fraction(260, 3)
    assert summary.open_requests == 0 and not summary.action_needed


def test_registry_summary_flags_expired_and_overdue(
        seeded: Store, rare: RareBloodStore) -> None:
    freeze(seeded, frozen_expires_on=date(2026, 12, 23))
    rare.create_request(rare_request(
        needed_by=datetime(2026, 12, 23, 10, tzinfo=timezone.utc)), actor=ACTOR)
    summary = rare.registry_summary(on=TODAY)
    assert summary.expired_frozen_units == 1
    assert summary.open_requests == 1 and summary.overdue_open_requests == 1
    assert summary.action_needed
    assert summary.frozen_units == 1


def test_match_and_ship_unavailable_unit_refused(
        frozen_seeded: Store, rare: RareBloodStore) -> None:
    rare.create_request(rare_request(), actor=ACTOR)
    rare.advance_request("REQ-1", rb.RequestStatus.SEARCHING, actor=ACTOR)
    rare.advance_request("REQ-1", rb.RequestStatus.MATCHED, actor=ACTOR,
                         matched_frozen_unit_id="FRZ-1")
    thaw(frozen_seeded, recovered_rbc_ml=100)  # fails QC, unit discarded
    refused("matched_unit_unavailable", lambda: rare.advance_request(
        "REQ-1", rb.RequestStatus.SHIPPED, actor=ACTOR))
    rare.create_request(rare_request(request_id="REQ-2"), actor=ACTOR)
    rare.advance_request("REQ-2", rb.RequestStatus.SEARCHING, actor=ACTOR)
    refused("matched_unit_unavailable", lambda: rare.advance_request(
        "REQ-2", rb.RequestStatus.MATCHED, actor=ACTOR,
        matched_frozen_unit_id="FRZ-1"))
