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

Gene / alleles / antigens contributed:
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

Lewis (Lea/Leb) has no gene on this panel, so a genotype never
predicts it: untested stays untyped, exactly as in phenotyping.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline.blood import AboGroup, BloodGroup
from veinline.failures import reject
from veinline.phenotypes import ANTIGEN_ORDER, DonorPhenotype, PhenotypeMethod
from veinline.records import Noted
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
class GenotypePanel(Noted):
    """One donor's molecular panel result, replaced whole on re-test.

    ``calls`` may cover a subset of the panel genes (a partial panel
    predicts only what it tested). Recording replaces the previous
    panel whole, so stored calls are always one laboratory result.
    """

    donor_id: str
    calls: tuple[AlleleCall, ...]
    tested_at: datetime
    assay: str = "blood_group_genotyping_panel"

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


@dataclass(frozen=True)
class VariantFlag:
    """A clinically notable variant the panel found, with its alleles."""

    code: str
    label: str
    gene: Gene
    alleles: tuple[str, ...]


@dataclass(frozen=True)
class PredictedPhenotype:
    """The phenotype a genotype panel predicts, gene by gene.

    ``positive_antigens``/``negative_antigens`` cover only the known
    extended antigens whose gene was tested, in reporting order;
    ABO and D are reported separately because they are the donor's
    blood group, not extended typing. ``None`` ABO/D means that gene
    was not on the panel result, never a negative prediction.
    """

    donor_id: str
    tested_genes: tuple[Gene, ...]
    abo_group: AboGroup | None
    a_subgroup: str | None
    d_positive: bool | None
    d_expression: str | None
    positive_antigens: tuple[str, ...]
    negative_antigens: tuple[str, ...]
    variant_flags: tuple[VariantFlag, ...] = ()

    @property
    def antigen_negative_set(self) -> frozenset[str]:
        """Predicted antigen-negatives, ready for rare-donor matching."""
        return frozenset(self.negative_antigens)

    @property
    def blood_group(self) -> BloodGroup | None:
        """Predicted ABO/Rh group, when both genes were tested."""
        if self.abo_group is None or self.d_positive is None:
            return None
        return BloodGroup.parse(self.abo_group.value + ("+" if self.d_positive else "-"))

    def has_flag(self, code: str) -> bool:
        return any(flag.code == code for flag in self.variant_flags)

    def as_phenotype(self, tested_at: datetime) -> DonorPhenotype:
        """This prediction as a phenotype, for rare-donor classification."""
        return DonorPhenotype(donor_id=self.donor_id, tested_at=tested_at,
                              negative_antigens=self.negative_antigens,
                              positive_antigens=self.positive_antigens,
                              method=PhenotypeMethod.GENOTYPE,
                              notes="predicted from genotype panel")


def _variant_flags(panel: GenotypePanel) -> tuple[VariantFlag, ...]:
    """Aggregate variant alleles by flag code, in reporting order."""
    grouped: dict[str, list[tuple[Gene, str, str]]] = {}
    for call in panel.calls:
        for allele in call.alleles:
            effect = ALLELE_EFFECTS[call.gene][allele]
            if effect.flag:
                grouped.setdefault(effect.flag, []).append((call.gene, allele, effect.label))
    flags = []
    for code in VARIANT_FLAGS:
        hits = grouped.get(code)
        if not hits:
            continue
        label = "; ".join(dict.fromkeys(hit[2] for hit in hits))
        fy_call = panel.call_for(Gene.FY)
        silenced_both = fy_call is not None and len(hits) == len(fy_call.alleles)
        if code == "fy_gata_silencing" and silenced_both:
            # Both FY alleles silenced: no Duffy antigen reaches the
            # red cell at all, the classic Fy(a-b-) GATA picture.
            label = "Fy(a-b-) from GATA-silenced FY*02N.01"
        flags.append(VariantFlag(code=code, label=label, gene=hits[0][0],
                                 alleles=tuple(hit[1] for hit in hits)))
    return tuple(flags)


def predict_phenotype(panel: GenotypePanel) -> PredictedPhenotype:
    """Derive the predicted phenotype from a panel's allele pairs.

    The derivation is the module table and nothing else: union the
    antigens each allele contributes; a tested gene's remaining
    antigens are predicted negative. No allele is weighted, and no
    untested gene is inferred from another gene's result.
    """
    checked = validate_panel(panel)
    contributed: set[str] = set()
    covered: set[str] = set()
    for call in checked.calls:
        covered.update(GENE_ANTIGENS[call.gene])
        for allele in call.alleles:
            contributed.update(ALLELE_EFFECTS[call.gene][allele].antigens)
    abo_call, rhd_call = checked.call_for(Gene.ABO), checked.call_for(Gene.RHD)
    abo_group = None
    if abo_call is not None:
        abo_group = AboGroup("AB" if {"A", "B"} <= contributed else
                             "A" if "A" in contributed else
                             "B" if "B" in contributed else "O")
    a_subgroup = None
    if abo_call is not None and "ABO*A1" in abo_call.alleles:
        a_subgroup = "A1"
    elif abo_call is not None and "ABO*A2" in abo_call.alleles:
        a_subgroup = "A2"
    flags = _variant_flags(checked)
    d_positive = ("D" in contributed) if rhd_call is not None else None
    d_expression = None
    if rhd_call is not None:
        # A normal allele expresses normally whatever its partner is;
        # otherwise the most clinically notable variant names it.
        d_expression = ("normal" if "RHD*01" in rhd_call.alleles else
                        "partial" if any(f.code == "partial_d" for f in flags) else
                        "weak" if any(f.code == "weak_d" for f in flags) else
                        "del" if any(f.code == "del_d" for f in flags) else "negative")
    return PredictedPhenotype(
        donor_id=checked.donor_id, tested_genes=tuple(c.gene for c in checked.calls),
        abo_group=abo_group, a_subgroup=a_subgroup, d_positive=d_positive,
        d_expression=d_expression,
        positive_antigens=tuple(a for a in ANTIGEN_ORDER if a in contributed),
        negative_antigens=tuple(a for a in ANTIGEN_ORDER
                                if a in covered and a not in contributed),
        variant_flags=flags)


def parse_variant_flag(text: str) -> str:
    """Validate a variant flag code a caller asks donors by."""
    cleaned = text.strip().lower().replace("-", "_").replace(" ", "_")
    if cleaned not in VARIANT_FLAGS:
        reject(f"unknown variant flag {text!r}; expected one of {', '.join(VARIANT_FLAGS)}",
               "unknown_variant_flag")
    return cleaned


@dataclass(frozen=True)
class Discrepancy:
    """One place serology and genotype disagree, explained or not.

    ``explained`` discrepancies are the instructive ones a variant
    allele accounts for (a DEL donor typing D-negative); unexplained
    ones are sample-identity or recording problems until proven
    otherwise. Both are reported: explained is not the same as absent.
    """

    field: str
    kind: str
    serology: str
    genotype: str
    explained: bool
    explanation: str


def _abo_discrepancy(predicted: PredictedPhenotype, recorded: DonorPhenotype | None,
                     blood_group: BloodGroup | None) -> Discrepancy | None:
    if predicted.abo_group is None or blood_group is None:
        return None
    if predicted.abo_group is blood_group.abo:
        return None
    if recorded is not None and recorded.bombay and blood_group.abo is AboGroup.O:
        # Bombay red cells express no A/B antigen whatever ABO alleles
        # the donor carries, so an O-like type over A/B alleles is the
        # expected picture, not a mix-up.
        return Discrepancy("ABO", "bombay_masked_abo", blood_group.abo.value,
                           predicted.abo_group.value, True,
                           "Bombay (Oh) marker masks the ABO alleles")
    return Discrepancy("ABO", "abo_mismatch", blood_group.abo.value,
                       predicted.abo_group.value, False,
                       "recorded ABO group does not match the ABO alleles")


def _d_discrepancy(predicted: PredictedPhenotype,
                   recorded_group: BloodGroup | None) -> Discrepancy | None:
    if predicted.d_positive is None or recorded_group is None:
        return None
    if predicted.d_positive is recorded_group.rh_positive:
        return None
    serology = "D-positive" if recorded_group.rh_positive else "D-negative"
    if not recorded_group.rh_positive and predicted.d_expression in ("weak", "partial", "del"):
        labels = "; ".join(flag.label for flag in predicted.variant_flags
                           if flag.gene is Gene.RHD)
        return Discrepancy("D", "explained_d_variant", serology,
                           f"D-positive ({predicted.d_expression})", True,
                           f"{labels} can type D-negative on serology")
    return Discrepancy("D", "d_mismatch", serology,
                       "D-positive" if predicted.d_positive else "D-negative", False,
                       "recorded RhD type does not match the RHD alleles")


def _antigen_discrepancies(panel: GenotypePanel, predicted: PredictedPhenotype,
                           recorded: DonorPhenotype | None) -> list[Discrepancy]:
    if recorded is None:
        return []
    fy_genotype = panel.call_for(Gene.FY)
    weak_fyb_only = fy_genotype is not None and "FY*02" not in fy_genotype.alleles \
        and predicted.has_flag("weak_fyb")
    found = []
    for antigen in ANTIGEN_ORDER:
        serology_negative = antigen in recorded.negative_antigens
        if not serology_negative and antigen not in recorded.positive_antigens:
            continue  # untyped serology cannot disagree; prediction fills the gap
        genotype_negative = antigen in predicted.negative_antigens
        if antigen not in predicted.positive_antigens and not genotype_negative:
            continue  # gene untested (or Lewis): genotype makes no claim
        if serology_negative is genotype_negative:
            continue
        if antigen == "Fyb" and serology_negative and weak_fyb_only:
            found.append(Discrepancy(antigen, "explained_variant", "negative",
                                     "weak positive", True,
                                     "weak Fyb (Fy^x) can type Fyb-negative"))
            continue
        found.append(Discrepancy(
            antigen, "antigen_mismatch",
            "negative" if serology_negative else "positive",
            "negative" if genotype_negative else "positive", False,
            f"recorded {antigen} result does not match the genotype prediction"))
    return found


def discrepancies_for(panel: GenotypePanel, recorded: DonorPhenotype | None,
                      blood_group: BloodGroup | None) -> tuple[Discrepancy, ...]:
    """Every serology-vs-genotype disagreement for one donor.

    ``recorded`` is the stored phenotype snapshot (extended antigens
    plus the Bombay marker) and ``blood_group`` the donor's recorded
    ABO/Rh group; either may be absent, in which case only the other
    is compared. Concordant and untyped antigens produce nothing.
    """
    checked = validate_panel(panel)
    predicted = predict_phenotype(checked)
    found = [item for item in (_abo_discrepancy(predicted, recorded, blood_group),
                               _d_discrepancy(predicted, blood_group)) if item is not None]
    return tuple(found + _antigen_discrepancies(checked, predicted, recorded))


def describe_calls(panel: GenotypePanel) -> str:
    """One-line ``GENE allele/allele; ...`` spelling of a panel's calls."""
    return "; ".join(f"{call.gene.value} {'/'.join(call.alleles)}" for call in panel.calls)
