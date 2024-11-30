"""Store tests for donor phenotyping."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from conftest import ACTOR, NOW, TODAY, make_donor, refused
from test_phenotypes import phenotype
from veinline.blood import BloodGroup
from veinline.phenotype_store import PhenotypeStore
from veinline.phenotypes import PhenotypedDonor, PhenotypeMethod
from veinline.store import Store


@pytest.fixture()
def phenotypes(store_with_donor: Store) -> PhenotypeStore:
    return PhenotypeStore(store_with_donor)


def test_record_and_lookup_round_trip(phenotypes: PhenotypeStore, store_with_donor: Store) -> None:
    recorded = phenotypes.record_phenotype(phenotype(("K", "c"), ("E", "Fya"), notes="panel A"),
                                           actor=ACTOR)
    loaded = phenotypes.get_phenotype("D-1")
    assert loaded == recorded
    assert store_with_donor.schema_version >= 9
    trail = store_with_donor.audit_trail("phenotype", "D-1")
    assert [(row["action"], row["actor"]) for row in trail] == [("phenotype.recorded", ACTOR)]
    assert "negative c,K" in trail[0]["detail"]


def test_lookup_refusals_distinguish_donor_and_phenotype(phenotypes: PhenotypeStore) -> None:
    refused("phenotype_not_found", lambda: phenotypes.get_phenotype("D-1"))
    refused("donor_not_found", lambda: phenotypes.get_phenotype("D-404"))
    refused("donor_not_found", lambda: phenotypes.record_phenotype(
        phenotype(donor_id="D-404"), actor=ACTOR))
    refused("blank_actor", lambda: phenotypes.record_phenotype(phenotype(), actor=" "))


def test_extending_the_panel_needs_no_correction_reason(phenotypes: PhenotypeStore,
                                                        store_with_donor: Store) -> None:
    phenotypes.record_phenotype(phenotype(("K",), ("E",)), actor=ACTOR)
    later = NOW + timedelta(days=30)
    extended = phenotypes.record_phenotype(
        phenotype(("K", "Fya", "Fyb"), ("E",), tested_at=later,
                  method=PhenotypeMethod.GENOTYPE), actor=ACTOR)
    assert phenotypes.get_phenotype("D-1") == extended
    actions = [row["action"] for row in store_with_donor.audit_trail("phenotype", "D-1")]
    assert actions == ["phenotype.recorded", "phenotype.recorded"]


def test_correction_requires_reason_and_is_audited(phenotypes: PhenotypeStore,
                                                   store_with_donor: Store) -> None:
    phenotypes.record_phenotype(phenotype(("K", "c"), ("E",), bombay=True), actor=ACTOR)
    flipped = phenotype(("c",), ("E", "K"))
    refused("correction_reason_required",
            lambda: phenotypes.record_phenotype(flipped, actor=ACTOR))
    # The refused correction changed nothing.
    assert phenotypes.get_phenotype("D-1").negative_antigens == ("c", "K")
    phenotypes.record_phenotype(flipped, actor="tech-2",
                                correction_reason="repeat serology, sample swap found")
    loaded = phenotypes.get_phenotype("D-1")
    assert (loaded.negative_antigens, loaded.positive_antigens, loaded.bombay) == \
        (("c",), ("E", "K"), False)
    trail = store_with_donor.audit_trail("phenotype", "D-1")
    assert trail[-1]["action"] == "phenotype.corrected" and trail[-1]["actor"] == "tech-2"
    assert "K negative->positive" in trail[-1]["detail"]
    assert "Bombay marker cleared" in trail[-1]["detail"]
    assert "reason: repeat serology" in trail[-1]["detail"]


def test_dropping_a_result_is_also_a_correction(phenotypes: PhenotypeStore,
                                                store_with_donor: Store) -> None:
    phenotypes.record_phenotype(phenotype(("K", "c"), ("E",)), actor=ACTOR)
    refused("correction_reason_required", lambda: phenotypes.record_phenotype(
        phenotype(("K",), ("E",)), actor=ACTOR))
    phenotypes.record_phenotype(phenotype(("K",), ("E",)), actor=ACTOR,
                                correction_reason="c result belonged to another sample")
    detail = store_with_donor.audit_trail("phenotype", "D-1")[-1]["detail"]
    assert "c negative->untyped" in detail


def test_phenotypes_are_per_donor(store: Store) -> None:
    store.add_donor(make_donor("D-1", BloodGroup.O_NEG), actor=ACTOR)
    store.add_donor(make_donor("D-2", BloodGroup.A_POS), actor=ACTOR)
    per_donor_store = PhenotypeStore(store)
    per_donor_store.record_phenotype(phenotype(("K",), ()), actor=ACTOR)
    per_donor_store.record_phenotype(phenotype(("Fya", "Fyb"), (), donor_id="D-2"), actor=ACTOR)
    assert per_donor_store.get_phenotype("D-2").negative_antigens == ("Fya", "Fyb")
    assert per_donor_store.get_phenotype("D-1").negative_antigens == ("K",)



def seed_registry(store: Store) -> PhenotypeStore:
    """Six donors: rare, ordinary, deferred, and untyped mixes."""
    groups = {"D-1": BloodGroup.O_NEG, "D-2": BloodGroup.A_POS, "D-3": BloodGroup.O_POS,
              "D-4": BloodGroup.B_NEG, "D-5": BloodGroup.AB_POS, "D-6": BloodGroup.A_NEG}
    for donor_id, group in groups.items():
        store.add_donor(make_donor(donor_id, group), actor=ACTOR, today=TODAY)
    registry_store = PhenotypeStore(store)
    panels = {"D-1": (("Fya", "Fyb"), ("K",)), "D-2": (("K", "c"), ("E",)),
              "D-3": (("K",), ("c", "E")), "D-4": (("Jka", "Jkb"), ()),
              "D-6": (("S", "s"), ())}
    for donor_id, (negative, positive) in panels.items():
        registry_store.record_phenotype(phenotype(negative, positive, donor_id=donor_id),
                                        actor=ACTOR)
    store.update_donor_deferral("D-4", deferred_until=None, reason="medical",
                                permanently_deferred=True, actor=ACTOR)
    store.update_donor_deferral("D-6", deferred_until=date(2027, 1, 1), reason="travel",
                                permanently_deferred=False, actor=ACTOR)
    return registry_store


def ids(entries: tuple[PhenotypedDonor, ...]) -> list[str]:
    return [entry.donor_id for entry in entries]


def test_rare_registry_listing_and_filters(store: Store) -> None:
    phenotypes = seed_registry(store)
    registry = phenotypes.rare_donors(on=TODAY)
    assert ids(registry) == ["D-1", "D-2", "D-4", "D-6"]
    assert registry[0].classification.reasons == ("fy_a_b_negative",)
    assert [entry.active for entry in registry] == [True, True, False, False]
    assert ids(phenotypes.rare_donors(on=TODAY, active_only=True)) == ["D-1", "D-2"]
    assert ids(phenotypes.rare_donors(on=TODAY, required_antigens=("K",))) == ["D-2"]
    assert ids(phenotypes.rare_donors(on=TODAY, blood_group=BloodGroup.O_NEG)) == ["D-1"]
    assert ids(phenotypes.rare_donors(on=TODAY, limit=1, offset=1)) == ["D-2"]
    # Once the temporary deferral lapses the donor is recruitable again.
    assert ids(phenotypes.rare_donors(on=date(2027, 1, 1), active_only=True)) == \
        ["D-1", "D-2", "D-6"]
    refused("unknown_antigen", lambda: phenotypes.rare_donors(required_antigens=("Xg",)))
    refused("bad_page", lambda: phenotypes.rare_donors(limit=0))


def test_match_recruits_active_typed_negative_donors(store: Store) -> None:
    phenotypes = seed_registry(store)
    assert ids(phenotypes.match_donors(("K",), on=TODAY)) == ["D-2", "D-3"]
    # Patient group: compatible donors only, exact group first.
    assert ids(phenotypes.match_donors(("K",), blood_group=BloodGroup.A_POS, on=TODAY)) == \
        ["D-2", "D-3"]
    assert ids(phenotypes.match_donors(("Fya",), blood_group=BloodGroup.B_POS, on=TODAY)) == \
        ["D-1"]
    assert phenotypes.match_donors(("K",), blood_group=BloodGroup.B_NEG, on=TODAY) == ()
    # The only Jk(a-b-) donor is permanently deferred: no recruitment.
    assert phenotypes.match_donors(("Jka", "Jkb"), on=TODAY) == ()
    assert ids(phenotypes.match_donors(("K",), on=TODAY, limit=1, offset=1)) == ["D-3"]
    refused("match_without_requirements", lambda: phenotypes.match_donors((), on=TODAY))
    refused("duplicate_antigen_requirement",
            lambda: phenotypes.match_donors(("K", "K"), on=TODAY))


def test_coverage_counts_active_donors_only(store: Store) -> None:
    coverage = seed_registry(store).coverage(on=TODAY)
    assert (coverage.active_donors, coverage.typed_donors, coverage.rare_donors) == (4, 3, 2)
    assert coverage.percent == 75.0
    by_antigen = {item.antigen: item for item in coverage.by_antigen}
    assert len(by_antigen) == 16
    assert (by_antigen["K"].typed_donors, by_antigen["K"].negative_donors,
            by_antigen["K"].percent_typed) == (3, 2, 75.0)
    assert (by_antigen["Fya"].typed_donors, by_antigen["Fya"].negative_donors) == (1, 1)
    assert by_antigen["Jka"].typed_donors == 0  # typed donor is deferred, not active


def test_coverage_with_no_donors(store: Store) -> None:
    coverage = PhenotypeStore(store).coverage(on=TODAY)
    assert (coverage.active_donors, coverage.typed_donors, coverage.percent) == (0, 0, 0.0)
    assert all(item.percent_typed == 0.0 for item in coverage.by_antigen)
