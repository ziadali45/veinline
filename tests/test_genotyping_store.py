"""Store tests for molecular genotyping panels and reports."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import ACTOR, NOW, TODAY, make_donor, refused
from test_genotyping import panel
from test_phenotypes import phenotype
from veinline.blood import BloodGroup
from veinline.genotyping_store import GenotypingStore
from veinline.phenotype_store import PhenotypeStore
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




def add_donor(store: Store, donor_id: str, group: BloodGroup) -> None:
    store.add_donor(make_donor(donor_id, group), actor=ACTOR, today=TODAY)


def test_discrepancy_report_all_and_single(genotypes: GenotypingStore,
                                           store_with_donor: Store) -> None:
    # D-1 is O-; a DEL allele explains typing D-negative.
    genotypes.record_panel(panel("ABO=O/O", "RHD=01EL.1/01N.01", "KEL=02/02"), actor=ACTOR)
    add_donor(store_with_donor, "D-2", BloodGroup.A_POS)
    genotypes.record_panel(panel("ABO=A1/O", "RHD=01/01", donor_id="D-2"), actor=ACTOR)
    PhenotypeStore(store_with_donor).record_phenotype(
        phenotype(("Fya",), ("K",)), actor=ACTOR)  # K+ serology vs K- prediction
    reports = genotypes.discrepancy_report()
    assert [report.donor_id for report in reports] == ["D-1"]  # D-2 is concordant
    assert reports[0].has_recorded_phenotype and reports[0].unexplained == 1
    assert [(d.field, d.explained) for d in reports[0].discrepancies] == \
        [("D", True), ("K", False)]
    single = genotypes.discrepancy_report("D-2")
    assert len(single) == 1 and single[0].discrepancies == ()
    assert not single[0].has_recorded_phenotype
    refused("donor_not_found", lambda: genotypes.discrepancy_report("D-404"))
    add_donor(store_with_donor, "D-3", BloodGroup.B_NEG)
    refused("genotype_not_found", lambda: genotypes.discrepancy_report("D-3"))
    refused("bad_page", lambda: genotypes.discrepancy_report(limit=0))


def test_donors_by_variant_and_predicted_match(genotypes: GenotypingStore,
                                               store_with_donor: Store) -> None:
    genotypes.record_panel(panel("RHD=01W.1/01N.01", "KEL=02/02", "FY=02N.01/02N.01"),
                           actor=ACTOR)
    add_donor(store_with_donor, "D-2", BloodGroup.A_POS)
    genotypes.record_panel(panel("RHD=01W.2/01W.2", "KEL=01/02", donor_id="D-2"), actor=ACTOR)
    weak = genotypes.donors_by_variant("weak-d", on=TODAY)
    assert [entry.donor_id for entry in weak] == ["D-1", "D-2"]
    assert [e.donor_id for e in genotypes.donors_by_variant(
        "weak_d", required_antigens=("K",), on=TODAY)] == ["D-1"]
    assert [e.donor_id for e in genotypes.donors_by_variant(
        "fy_gata_silencing", on=TODAY)] == ["D-1"]
    refused("unknown_variant_flag", lambda: genotypes.donors_by_variant("bombay"))
    refused("unknown_antigen", lambda: genotypes.donors_by_variant(
        "weak_d", required_antigens=("Xg",)))
    matched = genotypes.predicted_match(("K", "Fya", "Fyb"), blood_group=BloodGroup.A_POS,
                                        on=TODAY)
    assert [entry.donor_id for entry in matched] == ["D-1"]  # O- donor, A+ patient
    assert genotypes.predicted_match(("K",), blood_group=BloodGroup.O_NEG, on=TODAY)[0] \
        .donor_id == "D-1"
    refused("match_without_requirements", lambda: genotypes.predicted_match(()))
    refused("bad_page", lambda: genotypes.predicted_match(("K",), offset=-1))


def test_predicted_match_excludes_deferred_and_untested(genotypes: GenotypingStore,
                                                        store_with_donor: Store) -> None:
    genotypes.record_panel(panel("KEL=02/02"), actor=ACTOR)
    assert [e.donor_id for e in genotypes.predicted_match(("K",), on=TODAY)] == ["D-1"]
    # Jka was never genotyped, so it cannot match however negative K is.
    assert genotypes.predicted_match(("Jka",), on=TODAY) == ()
    store_with_donor.execute("UPDATE donors SET permanently_deferred = 1 WHERE donor_id = 'D-1'")
    assert genotypes.predicted_match(("K",), on=TODAY) == ()
    assert genotypes.donors_by_variant("weak_d", active_only=True, on=TODAY) == ()


def test_variant_and_discrepancy_paging(genotypes: GenotypingStore,
                                        store_with_donor: Store) -> None:
    genotypes.record_panel(panel("RHD=01W.1/01N.01"), actor=ACTOR)
    for donor_id in ("D-2", "D-3"):
        add_donor(store_with_donor, donor_id, BloodGroup.O_NEG)
        genotypes.record_panel(panel("RHD=01W.2/01N.01", donor_id=donor_id), actor=ACTOR)
    first = genotypes.donors_by_variant("weak_d", on=TODAY, limit=2)
    rest = genotypes.donors_by_variant("weak_d", on=TODAY, limit=2, offset=2)
    assert [e.donor_id for e in first] == ["D-1", "D-2"]
    assert [e.donor_id for e in rest] == ["D-3"]
    reports = genotypes.discrepancy_report(limit=2)  # all three type D-negative
    assert [r.donor_id for r in reports] == ["D-1", "D-2"]
    assert [r.donor_id for r in genotypes.discrepancy_report(limit=2, offset=2)] == ["D-3"]
    assert all(r.unexplained == 0 for r in reports)  # every one is explained weak D


def test_predicted_match_exact_group_first(genotypes: GenotypingStore,
                                           store_with_donor: Store) -> None:
    genotypes.record_panel(panel("KEL=02/02"), actor=ACTOR)  # D-1 is O-
    add_donor(store_with_donor, "D-2", BloodGroup.A_NEG)
    genotypes.record_panel(panel("KEL=02/02", donor_id="D-2"), actor=ACTOR)
    add_donor(store_with_donor, "D-3", BloodGroup.A_POS)
    genotypes.record_panel(panel("KEL=02/02", donor_id="D-3"), actor=ACTOR)
    matched = genotypes.predicted_match(("K",), blood_group=BloodGroup.A_POS, on=TODAY)
    assert [e.donor_id for e in matched] == ["D-3", "D-1", "D-2"]
    only_negative = genotypes.predicted_match(("K",), blood_group=BloodGroup.A_NEG, on=TODAY)
    assert [e.donor_id for e in only_negative] == ["D-2", "D-1"]  # A+ cannot give to A-
