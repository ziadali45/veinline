"""Predicted phenotype and genotype/phenotype discrepancies.

Panels and allele calls live in veinline.genotyping_panel and are
re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.blood import AboGroup, BloodGroup
from veinline.failures import reject
from veinline.genotyping_panel import (
    ALLELE_EFFECTS,
    GENE_ANTIGENS,
    GENE_ORDER,
    VARIANT_FLAGS,
    AlleleCall,
    AlleleEffect,
    Gene,
    GenotypePanel,
    parse_allele_call,
    validate_panel,
)
from veinline.phenotypes import ANTIGEN_ORDER, DonorPhenotype, PhenotypeMethod

__all__ = [
    "ALLELE_EFFECTS",
    "GENE_ANTIGENS",
    "GENE_ORDER",
    "VARIANT_FLAGS",
    "AlleleCall",
    "AlleleEffect",
    "Discrepancy",
    "Gene",
    "GenotypePanel",
    "PredictedPhenotype",
    "VariantFlag",
    "describe_calls",
    "discrepancies_for",
    "parse_allele_call",
    "parse_variant_flag",
    "predict_phenotype",
    "validate_panel",
]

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
