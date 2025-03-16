"""Store tests for molecular genotyping panels and reports."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import ACTOR, NOW, refused
from test_genotyping import panel
from veinline.genotyping_store import GenotypingStore
from veinline.store import Store


@pytest.fixture()
def genotypes(store_with_donor: Store) -> GenotypingStore:
    return GenotypingStore(store_with_donor)


def test_record_and_lookup_round_trip(genotypes: GenotypingStore,
                                      store_with_donor: Store) -> None:
    recorded = genotypes.record_panel(
        panel("FY=01/02N.01", "RHD=01EL.1/01N.01", notes="run 7"), actor=ACTOR)
    assert genotypes.get_panel("D-1") == recorded
    assert [call.gene.value for call in recorded.calls] == ["RHD", "FY"]
    trail = store_with_donor.audit_trail("genotype", "D-1")
    assert [(row["action"], row["actor"]) for row in trail] == [("genotype.recorded", ACTOR)]
    assert "RHD RHD*01EL.1/RHD*01N.01" in trail[0]["detail"]
    assert "variants del_d,fy_gata_silencing" in trail[0]["detail"]


def test_lookup_refusals_distinguish_donor_and_panel(genotypes: GenotypingStore) -> None:
    refused("genotype_not_found", lambda: genotypes.get_panel("D-1"))
    refused("donor_not_found", lambda: genotypes.get_panel("D-404"))
    refused("genotype_not_found", lambda: genotypes.predicted_phenotype("D-1"))
    refused("donor_not_found", lambda: genotypes.record_panel(
        panel("KEL=01/02", donor_id="D-404"), actor=ACTOR))
    refused("blank_actor", lambda: genotypes.record_panel(panel("KEL=01/02"), actor=" "))


def test_predicted_phenotype_lookup(genotypes: GenotypingStore) -> None:
    genotypes.record_panel(panel("ABO=A2/O", "RHD=01W.1/01N.01", "KEL=02/02"), actor=ACTOR)
    predicted = genotypes.predicted_phenotype("D-1")
    assert predicted.blood_group is not None and predicted.blood_group.value == "A+"
    assert predicted.negative_antigens == ("K",)
    assert [flag.code for flag in predicted.variant_flags] == ["weak_d", "abo_a2_subgroup"]


def test_extending_the_panel_needs_no_correction_reason(genotypes: GenotypingStore,
                                                        store_with_donor: Store) -> None:
    genotypes.record_panel(panel("KEL=02/02"), actor=ACTOR)
    extended = genotypes.record_panel(
        panel("KEL=02/02", "JK=01/02", tested_at=NOW + timedelta(days=30)), actor=ACTOR)
    assert genotypes.get_panel("D-1") == extended
    actions = [row["action"] for row in store_with_donor.audit_trail("genotype", "D-1")]
    assert actions == ["genotype.recorded", "genotype.recorded"]


def test_reordering_alleles_is_not_a_correction(genotypes: GenotypingStore) -> None:
    genotypes.record_panel(panel("KEL=01/02"), actor=ACTOR)
    genotypes.record_panel(panel("KEL=02/01"), actor=ACTOR)  # same diploid call


def test_correction_requires_reason_and_is_audited(genotypes: GenotypingStore,
                                                   store_with_donor: Store) -> None:
    genotypes.record_panel(panel("KEL=01/02", "FY=01/01"), actor=ACTOR)
    changed = panel("KEL=02/02")
    refused("correction_reason_required", lambda: genotypes.record_panel(changed, actor=ACTOR))
    assert genotypes.get_panel("D-1").call_for(
        genotypes.get_panel("D-1").calls[0].gene) is not None
    genotypes.record_panel(changed, actor="tech-2",
                           correction_reason="repeat panel, sample swap found")
    assert [call.gene.value for call in genotypes.get_panel("D-1").calls] == ["KEL"]
    trail = store_with_donor.audit_trail("genotype", "D-1")
    assert trail[-1]["action"] == "genotype.corrected" and trail[-1]["actor"] == "tech-2"
    assert "KEL KEL*01/KEL*02->KEL*02/KEL*02" in trail[-1]["detail"]
    assert "FY FY*01/FY*01 dropped" in trail[-1]["detail"]
    assert "reason: repeat panel" in trail[-1]["detail"]
