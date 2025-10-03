"""Rare blood store: audited registry, search, frozen stock, requests."""

from dataclasses import replace
from datetime import date, datetime, timezone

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


def test_register_donor_audited_and_duplicate_refused(store: Store) -> None:
    stored = seed_rare_donor(store)
    assert stored.actor == ACTOR and stored.negative_antigens == ("K", "Fya", "Jra")
    rare = RareBloodStore(store)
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


def test_search_profile_ranks_and_filters(store: Store) -> None:
    seed_rare_donor(store, "D-1", BloodGroup.O_NEG)
    seed_rare_donor(store, "D-2", BloodGroup.A_NEG,
                    negative_antigens=("Jra", "K"))
    seed_rare_donor(store, "D-3", BloodGroup.O_NEG,
                    status=rb.RegistryStatus.PAUSED)
    rare = RareBloodStore(store)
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
