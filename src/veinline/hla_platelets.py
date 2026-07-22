"""HLA-matched platelet donor grading and selection.

Typing, antibody panels, corrected count increments, and
refractoriness live in veinline.hla_platelets_typing and are
re-exported here."""

from __future__ import annotations

from dataclasses import dataclass

from veinline.hla_platelets_typing import (
    HIGHLY_SENSITISED_PRA,
    KNOWN_SPECIFICITIES,
    PLATELET_LOCI,
    REFRACTORY_POOR_STREAK,
    AntibodyPanel,
    CciEpisode,
    CciTiming,
    DonorHlaTyping,
    PatientHlaTyping,
    PlateletHlaTyping,
    RefractorinessAssessment,
    RefractorinessStatus,
    Sensitisation,
    antigen_of,
    assess_refractoriness,
    check_specificities_not_self,
    parse_platelet_typing,
    parse_specificities,
    validate_antibody_panel,
    validate_cci_episode,
    validate_donor_typing,
    validate_patient_typing,
    validate_platelet_typing,
    validate_specificities,
)
from veinline.validation import ParseableEnum

__all__ = [
    "HIGHLY_SENSITISED_PRA",
    "KNOWN_SPECIFICITIES",
    "PLATELET_LOCI",
    "REFRACTORY_POOR_STREAK",
    "AntibodyPanel",
    "CciEpisode",
    "CciTiming",
    "CrossmatchResult",
    "DonorHlaTyping",
    "DonorMatch",
    "PatientHlaTyping",
    "PlateletHlaTyping",
    "PlateletMatchGrade",
    "PlateletSelection",
    "RefractorinessAssessment",
    "RefractorinessStatus",
    "Sensitisation",
    "antigen_of",
    "assess_refractoriness",
    "check_specificities_not_self",
    "grade_donor",
    "parse_platelet_typing",
    "parse_specificities",
    "select_donors",
    "validate_antibody_panel",
    "validate_cci_episode",
    "validate_donor_typing",
    "validate_patient_typing",
    "validate_platelet_typing",
    "validate_specificities",
]

class PlateletMatchGrade(ParseableEnum):
    """Duquesne match grade by mismatched donor antigens.

    A: no mismatched antigen. BU: one mismatch, cross-reactive with
    a patient antigen. BX: one mismatch, not cross-reactive. C: two
    mismatches. D: three or four. A and BU are the grades a service
    plans on; BX is usable, C and D are last resorts.
    """

    A = "A"
    BU = "BU"
    BX = "BX"
    C = "C"
    D = "D"

    @property
    def rank(self) -> int:
        return _GRADE_RANKS[self]


_GRADE_RANKS = {PlateletMatchGrade.A: 0, PlateletMatchGrade.BU: 1,
                PlateletMatchGrade.BX: 2, PlateletMatchGrade.C: 3,
                PlateletMatchGrade.D: 4}

# Cross-reactive groups (CREGs): antigens sharing public epitopes, so
# a mismatch inside the patient's own group is the lesser offence the
# BU grade records. This is the service's closed table over the
# panel antigens; an antigen may sit in more than one group.
CROSS_REACTIVE_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"A1", "A3", "A11", "A29", "A30", "A31"}),
    frozenset({"A2", "A23", "A24", "A68"}),
    frozenset({"A26", "A33"}),
    frozenset({"A29", "A30", "A31", "A32", "A33", "A74"}),
    frozenset({"B18", "B35", "B51"}),
    frozenset({"B7", "B13", "B27", "B40"}),
    frozenset({"B8", "B14", "B18", "B38", "B39"}),
    frozenset({"B13", "B40", "B44", "B49"}),
    frozenset({"B15", "B57", "B58"}),
)


def _cross_reactive(mismatched: str, patient_antigens: tuple[str, ...]) -> bool:
    return any(mismatched in group and set(patient_antigens) & group
               for group in CROSS_REACTIVE_GROUPS)


class CrossmatchResult(ParseableEnum):
    """Platelet crossmatch of this donor against the patient's serum."""

    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    NOT_TESTED = "not_tested"


@dataclass(frozen=True)
class DonorMatch:
    """One typed donor judged for one patient, grade and exclusions."""

    donor_id: str
    grade: PlateletMatchGrade
    mismatched_antigens: tuple[str, ...]
    cross_reactive_antigens: tuple[str, ...]
    antibody_conflicts: tuple[str, ...]
    crossmatch: CrossmatchResult = CrossmatchResult.NOT_TESTED

    @property
    def mismatch_count(self) -> int:
        return len(self.mismatched_antigens)

    @property
    def antigen_negative(self) -> bool:
        """True when the donor carries nothing the patient targets."""
        return not self.antibody_conflicts

    @property
    def selectable(self) -> bool:
        """Antigen-negative and not crossmatch-incompatible."""
        return self.antigen_negative and self.crossmatch is not CrossmatchResult.INCOMPATIBLE

    @property
    def reason_codes(self) -> tuple[str, ...]:
        reasons = []
        if self.antibody_conflicts:
            reasons.append("antibody_targeted_antigen")
        if self.crossmatch is CrossmatchResult.INCOMPATIBLE:
            reasons.append("crossmatch_incompatible")
        return tuple(reasons)


def grade_donor(patient: PlateletHlaTyping, donor: PlateletHlaTyping, *, donor_id: str,
                specificities: tuple[str, ...] = (),
                crossmatch: CrossmatchResult = CrossmatchResult.NOT_TESTED) -> DonorMatch:
    """Grade one donor: mismatched antigens, CREGs, antibody conflicts.

    Mismatches count distinct donor antigens the patient lacks, so a
    homozygous donor mismatched at one antigen counts one, and a
    donor allele the patient also carries never counts however the
    second allele differs. Antibody conflicts are separate from the
    grade: an A-grade donor cannot conflict (its antigens are the
    patient's own), but a BU donor still can, and then it is out.
    """
    patient_antigens = validate_platelet_typing(patient).antigens
    donor_antigens = validate_platelet_typing(donor).antigens
    mismatched = tuple(name for name in donor_antigens if name not in patient_antigens)
    cross = tuple(name for name in mismatched if _cross_reactive(name, patient_antigens))
    conflicts = tuple(name for name in donor_antigens if name in set(specificities))
    match len(mismatched):
        case 0:
            grade = PlateletMatchGrade.A
        case 1:
            grade = PlateletMatchGrade.BU if cross else PlateletMatchGrade.BX
        case 2:
            grade = PlateletMatchGrade.C
        case _:
            grade = PlateletMatchGrade.D
    return DonorMatch(donor_id, grade, mismatched, cross, conflicts, crossmatch)


@dataclass(frozen=True)
class PlateletSelection:
    """Ranked selectable donors beside the excluded, with reasons."""

    ranked: tuple[DonorMatch, ...]
    excluded: tuple[DonorMatch, ...]

    @property
    def best(self) -> DonorMatch | None:
        return self.ranked[0] if self.ranked else None

    @property
    def has_match(self) -> bool:
        return bool(self.ranked)


def select_donors(patient: PlateletHlaTyping,
                  donors: tuple[tuple[str, PlateletHlaTyping], ...], *,
                  specificities: tuple[str, ...] = (),
                  crossmatch: dict[str, CrossmatchResult] | None = None) -> PlateletSelection:
    """Rank typed donors for a patient, best first.

    Grade decides first; within a grade a crossmatch-compatible
    donor outranks an untested one, because compatibility is
    evidence and untested is merely hope. The donor identifier
    tie-break keeps the order stable between searches. Excluded
    donors (antibody-targeted or crossmatch-incompatible) are
    reported, not hidden, in the same grade order.
    """
    results = crossmatch or {}
    judged = [grade_donor(patient, typing, donor_id=donor_id, specificities=specificities,
                          crossmatch=results.get(donor_id, CrossmatchResult.NOT_TESTED))
              for donor_id, typing in donors]
    def order(match: DonorMatch) -> tuple[int, bool, int, str]:
        return (match.grade.rank, match.crossmatch is not CrossmatchResult.COMPATIBLE,
                match.mismatch_count, match.donor_id)
    ranked = tuple(sorted((m for m in judged if m.selectable), key=order))
    excluded = tuple(sorted((m for m in judged if not m.selectable), key=order))
    return PlateletSelection(ranked=ranked, excluded=excluded)
