"""Cord blood match grading, cell dose, and ranking.

HLA typing and unit records live in veinline.stemcell_unit and
are re-exported here."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction

# The closed allele panel per locus, as the suffix after the star.
# These are the common alleles the registry types at two-field
# resolution; anything else is a typing the service cannot record
from veinline.stemcell_unit import (
    ALLELES_PER_LOCUS,
    HLA_PANEL,
    CordUnit,
    CordUnitStatus,
    DiscardReason,
    HlaTyping,
    ProcessingStatus,
    checked_hla_allele,
    parse_hla_pair,
    parse_hla_typing,
    validate_hla,
    validate_unit,
)
from veinline.validation import (
    require_float_range,
    require_int_range,
)

__all__ = [
    "ALLELES_PER_LOCUS",
    "HLA_PANEL",
    "MIN_CD34_PER_KG",
    "MIN_MATCHED_ALLELES",
    "MIN_TNC_PER_KG",
    "TOTAL_ALLELES",
    "CellDose",
    "CordUnit",
    "CordUnitStatus",
    "DiscardReason",
    "HlaTyping",
    "MatchGrade",
    "ProcessingStatus",
    "UnitMatch",
    "assess_unit",
    "cell_dose",
    "checked_hla_allele",
    "match_grade",
    "parse_hla_pair",
    "parse_hla_typing",
    "rank_matches",
    "require_min_matched",
    "require_recipient_weight",
    "validate_hla",
    "validate_unit",
]

def require_recipient_weight(weight_kg: float) -> float:
    """Recipient weight for dose arithmetic, in the recordable range."""
    return require_float_range(weight_kg, "recipient_weight_kg", minimum=2.0, maximum=200.0,
                               message=f"recipient weight {weight_kg} kg is outside 2..200",
                               code="implausible_recipient_weight")


# A search never offers below 4/6: at three or more mismatches the
# graft-failure and GVHD risk is outside what this registry selects
# for, whatever the cell dose. Callers may demand 5/6 or 6/6.
MIN_MATCHED_ALLELES = 4
TOTAL_ALLELES = 6

# Dose adequacy floors per kilogram of recipient weight, the widely
# used cord selection thresholds: 2.5 x 10^7 total nucleated cells
# and 1.5 x 10^5 CD34+ cells. Both must be met; a high TNC does not
# compensate a low CD34 count, or the reverse.
MIN_TNC_PER_KG = 25_000_000
MIN_CD34_PER_KG = 150_000


@dataclass(frozen=True)
class MatchGrade:
    """Allele match between a unit and a recipient, locus by locus."""

    matched: int
    by_locus: tuple[tuple[str, int], ...]
    mismatched_loci: tuple[str, ...]

    @property
    def label(self) -> str:
        return f"{self.matched}/{TOTAL_ALLELES}"

    @property
    def acceptable(self) -> bool:
        return self.matched >= MIN_MATCHED_ALLELES


def match_grade(unit_hla: HlaTyping, recipient_hla: HlaTyping) -> MatchGrade:
    """Exact allele match grade, counted with multiplicity per locus.

    A locus scores the size of the multiset intersection of its two
    pairs: identical pairs score 2 (homozygous included), one shared
    allele scores 1, and a homozygous recipient matched by a single
    copy of that allele scores 1, not 2.
    """
    unit, recipient = validate_hla(unit_hla), validate_hla(recipient_hla)
    by_locus = []
    for (locus, unit_pair), (_, recipient_pair) in zip(unit.loci(), recipient.loci(),
                                                       strict=True):
        shared = sum((Counter(unit_pair) & Counter(recipient_pair)).values())
        by_locus.append((locus, shared))
    matched = sum(shared for _, shared in by_locus)
    mismatched = tuple(locus for locus, shared in by_locus if shared < ALLELES_PER_LOCUS)
    return MatchGrade(matched=matched, by_locus=tuple(by_locus), mismatched_loci=mismatched)


def require_min_matched(min_matched: int) -> int:
    """A search floor between the registry minimum and an exact match."""
    return require_int_range(min_matched, "min_matched", minimum=MIN_MATCHED_ALLELES,
                             maximum=TOTAL_ALLELES,
                             message=f"minimum match must be {MIN_MATCHED_ALLELES}.."
                                     f"{TOTAL_ALLELES} of {TOTAL_ALLELES} alleles",
                             code="invalid_min_match")


@dataclass(frozen=True)
class CellDose:
    """Exact dose per kilogram for one recipient weight, and its verdict."""

    tnc_per_kg: Fraction
    cd34_per_kg: Fraction
    shortfalls: tuple[str, ...]

    @property
    def adequate(self) -> bool:
        return not self.shortfalls


def cell_dose(unit: CordUnit, recipient_weight_kg: float) -> CellDose:
    """Dose per kilogram as exact fractions; the boundary itself passes.

    Weight enters as its decimal spelling, so 20 kg against
    500,000,000 nucleated cells is exactly 25,000,000/kg and adequate,
    while one cell fewer is not: no float rounding decides a graft.
    """
    weight = Fraction(str(require_recipient_weight(recipient_weight_kg)))
    tnc_per_kg = Fraction(unit.total_nucleated_cells) / weight
    cd34_per_kg = Fraction(unit.cd34_cells) / weight
    shortfalls = tuple(code for code, dose, floor in (
        ("tnc_dose_below_minimum", tnc_per_kg, MIN_TNC_PER_KG),
        ("cd34_dose_below_minimum", cd34_per_kg, MIN_CD34_PER_KG)) if dose < floor)
    return CellDose(tnc_per_kg=tnc_per_kg, cd34_per_kg=cd34_per_kg, shortfalls=shortfalls)


@dataclass(frozen=True)
class UnitMatch:
    """One unit assessed for one recipient: grade, dose, and verdict."""

    unit: CordUnit
    grade: MatchGrade
    dose: CellDose
    min_matched: int = MIN_MATCHED_ALLELES

    @property
    def adequate(self) -> bool:
        return self.grade.matched >= self.min_matched and self.dose.adequate

    @property
    def refusal_codes(self) -> tuple[str, ...]:
        """Why this unit is not adequate, empty when it is."""
        match = ("hla_match_below_minimum",) if self.grade.matched < self.min_matched else ()
        return match + self.dose.shortfalls


def assess_unit(unit: CordUnit, recipient_hla: HlaTyping, recipient_weight_kg: float,
                *, min_matched: int = MIN_MATCHED_ALLELES) -> UnitMatch:
    """Grade and dose one unit for one recipient in a single verdict."""
    return UnitMatch(unit=unit, grade=match_grade(unit.hla, recipient_hla),
                     dose=cell_dose(unit, recipient_weight_kg),
                     min_matched=require_min_matched(min_matched))


def rank_matches(matches: list[UnitMatch]) -> tuple[UnitMatch, ...]:
    """Best first: adequate, then grade, then TNC and CD34 dose, then id.

    Adequacy outranks grade, so a selectable 4/6 unit is never buried
    under a 6/6 unit whose dose cannot engraft this recipient; the
    identifier tie-break keeps the order stable between searches.
    """
    return tuple(sorted(matches, key=lambda match: (
        not match.adequate, -match.grade.matched, -match.dose.tnc_per_kg,
        -match.dose.cd34_per_kg, match.unit.unit_id)))
