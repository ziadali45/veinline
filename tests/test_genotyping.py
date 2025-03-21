"""Domain tests for molecular genotyping: panel, prediction, discrepancies."""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import NOW, refused
from veinline import genotyping as genotyping_module
from veinline.blood import AboGroup, BloodGroup
from veinline.genotyping import (
    ALLELE_EFFECTS,
    GENE_ANTIGENS,
    Gene,
    GenotypePanel,
    discrepancies_for,
    parse_allele_call,
    parse_variant_flag,
    predict_phenotype,
    validate_panel,
)
from veinline.orders import KNOWN_ANTIGENS
from veinline.phenotypes import DonorPhenotype, PhenotypeMethod, classify_rare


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




@pytest.mark.parametrize(("calls", "abo", "subgroup", "d_positive", "expression"), [
    (("ABO=A1/B", "RHD=01/01N.01"), AboGroup.AB, "A1", True, "normal"),
    (("ABO=A2/O", "RHD=01W.2/01N.01"), AboGroup.A, "A2", True, "weak"),
    (("ABO=B/O", "RHD=06.01/01N.01"), AboGroup.B, None, True, "partial"),
    (("ABO=O/O", "RHD=01EL.1/01N.01"), AboGroup.O, None, True, "del"),
    (("ABO=O/O", "RHD=01N.01/01N.01"), AboGroup.O, None, False, "negative"),
    (("ABO=A1/A2", "RHD=01/01W.1"), AboGroup.A, "A1", True, "normal"),
    (("KEL=01/02",), None, None, None, None),  # untested genes predict nothing
])
def test_predict_abo_and_d(calls: tuple[str, ...], abo: AboGroup | None,
                           subgroup: str | None, d_positive: bool | None,
                           expression: str | None) -> None:
    predicted = predict_phenotype(panel(*calls))
    assert (predicted.abo_group, predicted.a_subgroup) == (abo, subgroup)
    assert (predicted.d_positive, predicted.d_expression) == (d_positive, expression)


def test_predict_blood_group_needs_both_genes() -> None:
    assert predict_phenotype(panel("ABO=A2/B", "RHD=01W.3/01N.01")).blood_group is \
        BloodGroup.AB_POS
    assert predict_phenotype(panel("ABO=O/O")).blood_group is None
    assert predict_phenotype(panel("RHD=01N.01/01N.01")).blood_group is None


@pytest.mark.parametrize(("calls", "positive", "negative"), [
    (("RHCE=Ce/ce",), ("C", "c", "e"), ("E",)),
    (("RHCE=cE/cE",), ("c", "E"), ("C", "e")),
    (("RHCE=CE/ce",), ("C", "c", "E", "e"), ()),
    (("KEL=02/02",), ("k",), ("K",)),
    (("KEL=01/01",), ("K",), ("k",)),
    (("FY=01/02N.01",), ("Fya",), ("Fyb",)),  # GATA allele expresses no Fyb
    (("FY=02N.01/02N.01",), (), ("Fya", "Fyb")),
    (("FY=02W.01/02N.01",), ("Fyb",), ("Fya",)),
    (("JK=01/02N.01",), ("Jka",), ("Jkb",)),
    (("JK=02N.01/02N.01",), (), ("Jka", "Jkb")),
    (("GYPA=01/01", "GYPB=04/03N.01"), ("s", "M"), ("S", "N")),
    (("GYPB=03N.01/03N.01",), (), ("S", "s")),
])
def test_predict_extended_antigens(calls: tuple[str, ...], positive: tuple[str, ...],
                                   negative: tuple[str, ...]) -> None:
    predicted = predict_phenotype(panel(*calls))
    assert predicted.positive_antigens == positive
    assert predicted.negative_antigens == negative
    assert predicted.antigen_negative_set == frozenset(negative)
    assert "Lea" not in predicted.positive_antigens + predicted.negative_antigens


def test_predict_variant_flags_aggregate_by_code() -> None:
    predicted = predict_phenotype(panel(
        "RHD=01W.1/01W.2", "FY=02N.01/02N.01", "ABO=A2/O"))
    assert [(f.code, f.alleles) for f in predicted.variant_flags] == [
        ("weak_d", ("RHD*01W.1", "RHD*01W.2")),
        ("fy_gata_silencing", ("FY*02N.01", "FY*02N.01")),
        ("abo_a2_subgroup", ("ABO*A2",))]
    labels = {f.code: f.label for f in predicted.variant_flags}
    assert labels["weak_d"] == "weak D type 1; weak D type 2"
    assert labels["fy_gata_silencing"].startswith("Fy(a-b-)")
    assert predicted.has_flag("weak_d") and not predicted.has_flag("del_d")
    single = predict_phenotype(panel("FY=01/02N.01"))
    assert single.variant_flags[0].label == "GATA-silenced Fyb"


def test_predicted_negative_set_feeds_rare_classification() -> None:
    predicted = predict_phenotype(panel("FY=02N.01/02N.01", "KEL=02/02", "RHCE=ce/ce"))
    phenotype = predicted.as_phenotype(NOW)
    assert phenotype.method is PhenotypeMethod.GENOTYPE
    assert classify_rare(phenotype).reasons[:2] == ("fy_a_b_negative", "k_negative_rh_pattern")


def test_parse_variant_flag() -> None:
    assert parse_variant_flag("weak-d") == "weak_d"
    assert parse_variant_flag(" FY_GATA_SILENCING ") == "fy_gata_silencing"
    refused("unknown_variant_flag", lambda: parse_variant_flag("bombay"))




def recorded(negative: tuple[str, ...] = (), positive: tuple[str, ...] = (), *,
             bombay: bool = False) -> DonorPhenotype:
    return DonorPhenotype(donor_id="D-1", negative_antigens=negative,
                          positive_antigens=positive, tested_at=NOW, bombay=bombay)


def test_concordant_serology_has_no_discrepancies() -> None:
    genotype = panel("ABO=A1/O", "RHD=01/01N.01", "KEL=02/02", "FY=01/02N.01")
    # GATA-silenced Fyb typing negative is concordant, not a discrepancy.
    assert discrepancies_for(genotype, recorded(("K", "Fyb"), ("k", "Fya", "Lea")),
                             BloodGroup.A_POS) == ()


def test_untyped_and_untested_antigens_never_disagree() -> None:
    genotype = panel("KEL=01/02")  # predicts K+ k+, nothing else
    assert discrepancies_for(genotype, recorded(("Fya",), ("Lea",)), None) == ()
    assert discrepancies_for(genotype, None, BloodGroup.O_NEG) == ()


def test_antigen_mismatch_both_directions() -> None:
    genotype = panel("KEL=02/02", "JK=01/01")
    found = discrepancies_for(genotype, recorded(("Jka",), ("K",)), None)
    assert [(d.field, d.kind, d.serology, d.genotype, d.explained) for d in found] == [
        ("K", "antigen_mismatch", "positive", "negative", False),
        ("Jka", "antigen_mismatch", "negative", "positive", False)]


@pytest.mark.parametrize("alleles", ["01W.1/01N.01", "06.01/01N.01", "01EL.1/01EL.1"])
def test_variant_d_typing_negative_is_explained(alleles: str) -> None:
    found = discrepancies_for(panel(f"RHD={alleles}"), None, BloodGroup.O_NEG)
    assert len(found) == 1
    assert (found[0].field, found[0].kind, found[0].explained) == \
        ("D", "explained_d_variant", True)
    # The same variant typing D-positive is simply concordant.
    assert discrepancies_for(panel(f"RHD={alleles}"), None, BloodGroup.O_POS) == ()


@pytest.mark.parametrize(("calls", "group", "kind"), [
    (("RHD=01/01",), BloodGroup.O_NEG, "d_mismatch"),
    (("RHD=01N.01/01N.01",), BloodGroup.O_POS, "d_mismatch"),
    (("ABO=B/O",), BloodGroup.A_POS, "abo_mismatch"),
    (("ABO=O/O",), BloodGroup.AB_NEG, "abo_mismatch"),
])
def test_unexplained_group_mismatches(calls: tuple[str, ...], group: BloodGroup,
                                      kind: str) -> None:
    found = discrepancies_for(panel(*calls), None, group)
    assert [(d.kind, d.explained) for d in found] == [(kind, False)]


def test_bombay_masks_abo_alleles_but_only_over_an_o_type() -> None:
    genotype = panel("ABO=A1/B")
    found = discrepancies_for(genotype, recorded(bombay=True), BloodGroup.O_NEG)
    assert [(d.kind, d.explained, d.genotype) for d in found] == \
        [("bombay_masked_abo", True, "AB")]
    # A Bombay marker beside a recorded A group contradicts itself.
    clash = discrepancies_for(genotype, recorded(bombay=True), BloodGroup.A_NEG)
    assert [(d.kind, d.explained) for d in clash] == [("abo_mismatch", False)]
    assert discrepancies_for(panel("ABO=O/O"), recorded(bombay=True), BloodGroup.O_NEG) == ()


def test_weak_fyb_typing_negative_is_explained_only_without_normal_allele() -> None:
    weak = discrepancies_for(panel("FY=02W.01/02N.01"), recorded(("Fyb",)), None)
    assert [(d.field, d.kind, d.explained) for d in weak] == \
        [("Fyb", "explained_variant", True)]
    # A normal FY*02 beside the weak allele expresses Fyb normally.
    normal = discrepancies_for(panel("FY=02W.01/02"), recorded(("Fyb",)), None)
    assert [(d.kind, d.explained) for d in normal] == [("antigen_mismatch", False)]


def test_gata_fyb_typing_positive_is_unexplained() -> None:
    found = discrepancies_for(panel("FY=01/02N.01"), recorded((), ("Fyb",)), None)
    assert [(d.field, d.serology, d.genotype) for d in found] == \
        [("Fyb", "positive", "negative")]


@pytest.mark.parametrize(("call", "positive", "negative"), [
    ("RHCE=Ce/Ce", ("C", "e"), ("c", "E")),
    ("RHCE=cE/ce", ("c", "E", "e"), ("C",)),
    ("RHCE=CE/CE", ("C", "E"), ("c", "e")),
    ("KEL=01/02", ("K", "k"), ()),
    ("FY=01/02", ("Fya", "Fyb"), ()),
    ("FY=02/02", ("Fyb",), ("Fya",)),
    ("JK=02/02", ("Jkb",), ("Jka",)),
    ("GYPA=02/02", ("N",), ("M",)),
    ("GYPB=03/03", ("S",), ("s",)),
    ("GYPB=03/04", ("S", "s"), ()),
])
def test_each_haplotype_pair_derives_exactly(call: str, positive: tuple[str, ...],
                                             negative: tuple[str, ...]) -> None:
    derived = predict_phenotype(panel(call))
    assert (derived.positive_antigens, derived.negative_antigens) == (positive, negative)


@pytest.mark.parametrize(("call", "expression", "flag"), [
    ("RHD=01W.1/01W.1", "weak", "weak_d"),
    ("RHD=01W.3/01N.01", "weak", "weak_d"),
    ("RHD=05.01/01N.01", "partial", "partial_d"),
    ("RHD=06.01/06.01", "partial", "partial_d"),
    ("RHD=01EL.1/01EL.1", "del", "del_d"),
    ("RHD=01W.1/06.01", "partial", "partial_d"),  # partial names the expression
    ("RHD=01EL.1/01W.2", "weak", "weak_d"),
])
def test_d_variant_expression_precedence(call: str, expression: str, flag: str) -> None:
    d_prediction = predict_phenotype(panel(call))
    assert d_prediction.d_positive is True and d_prediction.d_expression == expression
    assert d_prediction.has_flag(flag)


def test_full_panel_prediction_is_complete_and_ordered() -> None:
    predicted = predict_phenotype(panel(
        "ABO=A1/B", "RHD=01/01", "RHCE=Ce/cE", "KEL=01/02", "FY=01/02", "JK=01/02",
        "GYPA=01/02", "GYPB=03/04"))
    assert predicted.tested_genes == tuple(Gene)
    assert predicted.positive_antigens == (
        "C", "c", "E", "e", "K", "k", "Fya", "Fyb", "Jka", "Jkb", "S", "s", "M", "N")
    assert predicted.negative_antigens == () and predicted.variant_flags == ()
    assert predicted.blood_group is BloodGroup.AB_POS and predicted.a_subgroup == "A1"


def test_describe_calls_spells_the_panel_for_audit_and_cli() -> None:
    checked = validate_panel(panel("FY=01/02N.01", "ABO=A1/O"))
    spelled = genotyping_module.describe_calls(checked)
    assert spelled == "ABO ABO*A1/ABO*O; FY FY*01/FY*02N.01"


def test_variant_flag_labels_name_the_clinical_picture() -> None:
    partial = predict_phenotype(panel("RHD=06.01/01N.01"))
    assert partial.variant_flags[0].label == "partial D (DVI)"
    assert partial.variant_flags[0].gene is Gene.RHD
    weak_fy = predict_phenotype(panel("FY=02W.01/01"))
    assert weak_fy.variant_flags[0].label == "weak Fyb (Fy^x)"
    assert weak_fy.positive_antigens == ("Fya", "Fyb")
