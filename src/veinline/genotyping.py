"""Molecular blood group genotyping: allele calls and prediction.

Serology types what red cells express today; genotyping reads the
alleles behind that expression. The distinction matters exactly where
the two disagree in instructive ways: a weak D, partial D, or DEL
donor may type D-negative or weakly D-positive while carrying an
``RHD`` allele, and a GATA-silenced ``FY*02N.01`` allele is present in
the genome while its Fyb antigen never reaches the red-cell surface.
This module is the service's closed allele panel and the documented
derivation table from allele pairs to predicted phenotype; alleles
outside the panel are refused, never guessed at.

Derivation table (one allele contributes the antigens listed; a
predicted antigen is positive when either allele contributes it, and
negative when its gene was tested and neither allele does):

===========  ============================  ==========================
Gene         Alleles                       Antigens contributed
===========  ============================  ==========================
ABO          *A1, *A2 / *B / *O            A / B / none
RHD          *01, *01W.1-.3, *05.01,       D (weak, partial, or DEL
             *06.01, *01EL.1 / *01N.01     expression) / none
RHCE         *Ce / *cE / *ce / *CE         C+e / c+E / c+e / C+E
KEL          *01 / *02                     K / k
FY           *01 / *02 / *02W.01 /         Fya / Fyb / weak Fyb /
             *02N.01 (GATA-silenced)       none on red cells
JK           *01 / *02 / *02N.01           Jka / Jkb / none
GYPA         *01 / *02                     M / N
GYPB         *03 / *04 / *03N.01           S / s / none
===========  ============================  ==========================

Lewis (Lea/Leb) has no gene on this panel, so a genotype never
predicts it: untested stays untyped, exactly as in phenotyping.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_text


class Gene(ParseableEnum):
    """Genes on the molecular panel, in reporting order."""

    ABO = "ABO"
    RHD = "RHD"
    RHCE = "RHCE"
    KEL = "KEL"
    FY = "FY"
    JK = "JK"
    GYPA = "GYPA"
    GYPB = "GYPB"


GENE_ORDER = tuple(Gene)

# Antigens each gene can settle. A tested gene predicts every antigen
# listed here one way or the other; an untested gene predicts none.
GENE_ANTIGENS: dict[Gene, tuple[str, ...]] = {
    Gene.ABO: ("A", "B"), Gene.RHD: ("D",), Gene.RHCE: ("C", "c", "E", "e"),
    Gene.KEL: ("K", "k"), Gene.FY: ("Fya", "Fyb"), Gene.JK: ("Jka", "Jkb"),
    Gene.GYPA: ("M", "N"), Gene.GYPB: ("S", "s"),
}


@dataclass(frozen=True)
class AlleleEffect:
    """What one panel allele contributes, and any variant it flags."""

    antigens: frozenset[str]
    flag: str = ""
    label: str = ""


def _effect(antigens: str, flag: str = "", label: str = "") -> AlleleEffect:
    return AlleleEffect(frozenset(antigens.split()) if antigens else frozenset(), flag, label)


# The closed panel. Variant alleles carry the flag code and clinical
# label a predicted phenotype reports; ordinary alleles carry neither.
ALLELE_EFFECTS: dict[Gene, dict[str, AlleleEffect]] = {
    Gene.ABO: {
        "ABO*A1": _effect("A"), "ABO*B": _effect("B"), "ABO*O": _effect(""),
        "ABO*A2": _effect("A", "abo_a2_subgroup", "A2 subgroup"),
    },
    Gene.RHD: {
        "RHD*01": _effect("D"), "RHD*01N.01": _effect(""),
        "RHD*01W.1": _effect("D", "weak_d", "weak D type 1"),
        "RHD*01W.2": _effect("D", "weak_d", "weak D type 2"),
        "RHD*01W.3": _effect("D", "weak_d", "weak D type 3"),
        "RHD*05.01": _effect("D", "partial_d", "partial D (DV)"),
        "RHD*06.01": _effect("D", "partial_d", "partial D (DVI)"),
        "RHD*01EL.1": _effect("D", "del_d", "DEL"),
    },
    Gene.RHCE: {
        "RHCE*Ce": _effect("C e"), "RHCE*cE": _effect("c E"),
        "RHCE*ce": _effect("c e"), "RHCE*CE": _effect("C E"),
    },
    Gene.KEL: {"KEL*01": _effect("K"), "KEL*02": _effect("k")},
    Gene.FY: {
        "FY*01": _effect("Fya"), "FY*02": _effect("Fyb"),
        "FY*02W.01": _effect("Fyb", "weak_fyb", "weak Fyb (Fy^x)"),
        "FY*02N.01": _effect("", "fy_gata_silencing", "GATA-silenced Fyb"),
    },
    Gene.JK: {
        "JK*01": _effect("Jka"), "JK*02": _effect("Jkb"), "JK*02N.01": _effect(""),
    },
    Gene.GYPA: {"GYPA*01": _effect("M"), "GYPA*02": _effect("N")},
    Gene.GYPB: {
        "GYPB*03": _effect("S"), "GYPB*04": _effect("s"), "GYPB*03N.01": _effect(""),
    },
}

# Variant flag codes a caller may ask about, in reporting order.
VARIANT_FLAGS = ("weak_d", "partial_d", "del_d", "fy_gata_silencing",
                 "weak_fyb", "abo_a2_subgroup")


@dataclass(frozen=True)
class AlleleCall:
    """One gene's diploid call: the two alleles the panel found."""

    gene: Gene
    allele_one: str
    allele_two: str

    @property
    def alleles(self) -> tuple[str, str]:
        return (self.allele_one, self.allele_two)

    @property
    def homozygous(self) -> bool:
        return self.allele_one == self.allele_two


@dataclass(frozen=True)
class GenotypePanel:
    """One donor's molecular panel result, replaced whole on re-test.

    ``calls`` may cover a subset of the panel genes (a partial panel
    predicts only what it tested). Recording replaces the previous
    panel whole, so stored calls are always one laboratory result.
    """

    donor_id: str
    calls: tuple[AlleleCall, ...]
    tested_at: datetime
    assay: str = "blood_group_genotyping_panel"
    notes: str = ""

    def call_for(self, gene: Gene) -> AlleleCall | None:
        return next((call for call in self.calls if call.gene is gene), None)


def _checked_allele(gene: Gene, allele: str) -> str:
    cleaned = allele.strip()
    if cleaned not in ALLELE_EFFECTS[gene]:
        known = ", ".join(sorted(ALLELE_EFFECTS[gene]))
        reject(f"allele {allele!r} is not on the {gene.value} panel; expected {known}",
               "unknown_allele")
    return cleaned


def validate_panel(panel: GenotypePanel) -> GenotypePanel:
    """Normalise a panel into reporting order, refusing bad calls.

    Alleles within a call are sorted, so the same diploid result
    recorded in either order is the same stored fact (and never a
    spurious correction). Duplicate genes are a recording error.
    """
    require_aware(panel.tested_at)
    donor_id = require_text(panel.donor_id, "donor_id", message="donor id must not be blank")
    assay = require_text(panel.assay, "assay", message="assay must not be blank")
    if not panel.calls:
        reject("a genotype panel needs at least one gene call", "genotype_without_calls")
    genes = [call.gene for call in panel.calls]
    if len(set(genes)) != len(genes):
        repeated = sorted({gene.value for gene in genes if genes.count(gene) > 1})
        reject(f"gene(s) {repeated} called more than once in one panel", "duplicate_gene_call")
    checked = []
    for call in panel.calls:
        pair = sorted(_checked_allele(call.gene, allele) for allele in call.alleles)
        checked.append(AlleleCall(call.gene, pair[0], pair[1]))
    checked.sort(key=lambda call: GENE_ORDER.index(call.gene))
    return replace(panel, donor_id=donor_id, calls=tuple(checked), assay=assay,
                   notes=panel.notes.strip())


def parse_allele_call(text: str) -> AlleleCall:
    """Parse ``GENE=allele/allele`` as operators write it on the CLI.

    Alleles may be full (``FY=FY*01/FY*02N.01``) or the suffix after
    the gene's star (``FY=01/02N.01``, ``RHCE=Ce/ce``); both spell
    the same panel allele. Anything else is refused, not repaired.
    """
    gene_text, separator, pair_text = text.partition("=")
    alleles = pair_text.split("/")
    try:
        first, second = alleles
    except ValueError:
        first = second = ""
    if not separator or not first.strip() or not second.strip():
        reject(f"genotype call {text!r} must look like GENE=allele/allele",
               "malformed_genotype_call")
    gene = Gene.parse(gene_text.strip())
    expanded = tuple(part.strip() if "*" in part else f"{gene.value}*{part.strip()}"
                     for part in alleles)
    return AlleleCall(gene, expanded[0], expanded[1])
