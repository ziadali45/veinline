"""Domain tests for molecular genotyping: panel, prediction, discrepancies."""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import NOW, refused
from veinline.genotyping import (
    ALLELE_EFFECTS,
    GENE_ANTIGENS,
    Gene,
    GenotypePanel,
    parse_allele_call,
    validate_panel,
)
from veinline.orders import KNOWN_ANTIGENS


def panel(*calls: str, donor_id: str = "D-1", tested_at: datetime = NOW,
          assay: str = "blood_group_genotyping_panel", notes: str = "") -> GenotypePanel:
    return GenotypePanel(donor_id=donor_id, calls=tuple(parse_allele_call(c) for c in calls),
                         tested_at=tested_at, assay=assay, notes=notes)


def test_panel_covers_the_documented_genes_and_antigens() -> None:
    assert [gene.value for gene in Gene] == ["ABO", "RHD", "RHCE", "KEL", "FY", "JK",
                                             "GYPA", "GYPB"]
    covered = {antigen for antigens in GENE_ANTIGENS.values() for antigen in antigens}
    # Lewis has no gene on the panel; every other known antigen is settled.
    assert covered == (KNOWN_ANTIGENS - {"Lea", "Leb"}) | {"A", "B", "D"}
    for gene, alleles in ALLELE_EFFECTS.items():
        assert alleles, gene
        for allele, effect in alleles.items():
            assert allele.startswith(f"{gene.value}*")
            assert effect.antigens <= set(GENE_ANTIGENS[gene])


def test_validate_orders_genes_and_alleles_and_strips_text() -> None:
    checked = validate_panel(panel("KEL=02/01", "ABO=O/A1", notes=" run 7 "))
    assert [(c.gene, c.alleles) for c in checked.calls] == [
        (Gene.ABO, ("ABO*A1", "ABO*O")), (Gene.KEL, ("KEL*01", "KEL*02"))]
    assert checked.notes == "run 7"
    assert checked.call_for(Gene.KEL) is not None
    assert checked.call_for(Gene.FY) is None
    assert not checked.calls[0].homozygous
    assert validate_panel(panel("FY=01/01")).calls[0].homozygous


@pytest.mark.parametrize(("candidate", "code"), [
    (panel(), "genotype_without_calls"),
    (panel("KEL=01/02", "KEL=02/02"), "duplicate_gene_call"),
    (panel("KEL=01/03"), "unknown_allele"),
    (panel("FY=KEL*01/02"), "unknown_allele"),  # another gene's allele is not this gene's
    (panel("ABO=A3/O"), "unknown_allele"),
    (panel("KEL=01/02", donor_id="  "), "blank_donor_id"),
    (panel("KEL=01/02", assay=" "), "blank_assay"),
    (panel("KEL=01/02", tested_at=datetime(2026, 12, 24, 9, 30)), "naive_datetime"),
])
def test_validate_refusals(candidate: GenotypePanel, code: str) -> None:
    refused(code, lambda: validate_panel(candidate))


@pytest.mark.parametrize(("text", "gene", "alleles"), [
    ("FY=FY*01/FY*02N.01", Gene.FY, ("FY*01", "FY*02N.01")),
    ("FY=01/02N.01", Gene.FY, ("FY*01", "FY*02N.01")),
    ("RHCE=Ce/ce", Gene.RHCE, ("RHCE*Ce", "RHCE*ce")),
    ("rhd=01W.1/01N.01", Gene.RHD, ("RHD*01W.1", "RHD*01N.01")),
    (" GYPA = 01 / 02 ", Gene.GYPA, ("GYPA*01", "GYPA*02")),
])
def test_parse_allele_call_spellings(text: str, gene: Gene, alleles: tuple[str, str]) -> None:
    call = parse_allele_call(text)
    assert (call.gene, call.alleles) == (gene, alleles)


@pytest.mark.parametrize(("text", "code"), [
    ("KEL01/02", "malformed_genotype_call"),
    ("KEL=01", "malformed_genotype_call"),
    ("KEL=01/02/02", "malformed_genotype_call"),
    ("KEL=/02", "malformed_genotype_call"),
    ("HLA=01/02", "unknown_gene"),
])
def test_parse_allele_call_refusals(text: str, code: str) -> None:
    refused(code, lambda: parse_allele_call(text))
