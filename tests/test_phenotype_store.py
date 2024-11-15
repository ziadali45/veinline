"""Store tests for donor phenotyping."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, make_donor, refused
from test_phenotypes import phenotype
from veinline.blood import BloodGroup
from veinline.phenotype_store import PhenotypeStore
from veinline.phenotypes import PhenotypeMethod
from veinline.store import Store


def test_record_and_lookup_round_trip(store_with_donor: Store) -> None:
    phenotypes = PhenotypeStore(store_with_donor)
    recorded = phenotypes.record_phenotype(
        phenotype(("K", "c"), ("E", "Fya"), notes="panel A"), actor=ACTOR)
    loaded = phenotypes.get_phenotype("D-1")
    assert loaded == recorded
    assert store_with_donor.schema_version >= 9
    trail = store_with_donor.audit_trail("phenotype", "D-1")
    assert [(row["action"], row["actor"]) for row in trail] == [("phenotype.recorded", ACTOR)]
    assert "negative c,K" in trail[0]["detail"]


def test_lookup_refusals_distinguish_donor_and_phenotype(store_with_donor: Store) -> None:
    phenotypes = PhenotypeStore(store_with_donor)
    refused("phenotype_not_found", lambda: phenotypes.get_phenotype("D-1"))
    refused("donor_not_found", lambda: phenotypes.get_phenotype("D-404"))
    refused("donor_not_found", lambda: phenotypes.record_phenotype(
        phenotype(donor_id="D-404"), actor=ACTOR))
    refused("blank_actor", lambda: phenotypes.record_phenotype(phenotype(), actor=" "))


def test_extending_the_panel_needs_no_correction_reason(store_with_donor: Store) -> None:
    phenotypes = PhenotypeStore(store_with_donor)
    phenotypes.record_phenotype(phenotype(("K",), ("E",)), actor=ACTOR)
    later = NOW + timedelta(days=30)
    extended = phenotypes.record_phenotype(
        phenotype(("K", "Fya", "Fyb"), ("E",), tested_at=later,
                  method=PhenotypeMethod.GENOTYPE), actor=ACTOR)
    assert phenotypes.get_phenotype("D-1") == extended
    actions = [row["action"] for row in store_with_donor.audit_trail("phenotype", "D-1")]
    assert actions == ["phenotype.recorded", "phenotype.recorded"]


def test_correction_requires_reason_and_is_audited(store_with_donor: Store) -> None:
    phenotypes = PhenotypeStore(store_with_donor)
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


def test_dropping_a_result_is_also_a_correction(store_with_donor: Store) -> None:
    phenotypes = PhenotypeStore(store_with_donor)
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
    phenotypes = PhenotypeStore(store)
    phenotypes.record_phenotype(phenotype(("K",), ()), actor=ACTOR)
    phenotypes.record_phenotype(phenotype(("Fya", "Fyb"), (), donor_id="D-2"), actor=ACTOR)
    assert phenotypes.get_phenotype("D-2").negative_antigens == ("Fya", "Fyb")
    assert phenotypes.get_phenotype("D-1").negative_antigens == ("K",)
