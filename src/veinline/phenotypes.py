"""Donor phenotyping and rare-donor classification.

A phenotype is the extended antigen typing of one donor: which of the
known antigens (the closed ``KNOWN_ANTIGENS`` list shared with order
requirements) the donor's red cells lack and which they carry. Typing
is what lets the service find antigen-negative donors for patients
with antibodies, and donors whose combination is rare enough to keep
on a registry for recruitment. The Bombay (Oh) phenotype is an
explicit marker rather than an antigen result: it describes absent H
antigen, which the known-antigen list does not cover, and it must
never be inferred from ordinary typing.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline.failures import reject
from veinline.orders import KNOWN_ANTIGENS, normalise_antigens
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_text

# Clinical reporting order (Rh, Kell, Duffy, Kidd, MNS, Lewis); the set
# is exactly KNOWN_ANTIGENS, so completeness counts the same antigens
# an order line may require a unit to lack.
ANTIGEN_ORDER = ("C", "c", "E", "e", "K", "k", "Fya", "Fyb", "Jka", "Jkb",
                 "S", "s", "M", "N", "Lea", "Leb")


class PhenotypeMethod(ParseableEnum):
    SEROLOGY = "serology"
    GENOTYPE = "genotype"


@dataclass(frozen=True)
class DonorPhenotype:
    """One donor's antigen typing snapshot.

    ``negative_antigens`` are antigens tested and absent,
    ``positive_antigens`` tested and present; an antigen in neither
    tuple is untyped, which is not the same as negative. Recording a
    phenotype replaces the previous snapshot whole, so the stored
    panel is always one laboratory result, never a merge of panels
    typed at different times by different methods.
    """

    donor_id: str
    negative_antigens: tuple[str, ...]
    positive_antigens: tuple[str, ...]
    tested_at: datetime
    method: PhenotypeMethod = PhenotypeMethod.SEROLOGY
    bombay: bool = False
    notes: str = ""

    @property
    def typed_antigens(self) -> tuple[str, ...]:
        typed = set(self.negative_antigens) | set(self.positive_antigens)
        return tuple(name for name in ANTIGEN_ORDER if name in typed)

    def is_negative(self, antigen: str) -> bool:
        return antigen in self.negative_antigens


def _checked_results(names: tuple[str, ...]) -> tuple[str, ...]:
    """Validate one result tuple, returned in reporting order.

    Unknown names reuse the order-requirement refusal (same closed
    list, same code); a repeat within one tuple is a recording error
    with its own code rather than the requirement wording.
    """
    cleaned = tuple(name.strip() for name in names)
    if len(set(cleaned)) != len(cleaned):
        reject("an antigen result must not repeat within one phenotype",
               "duplicate_antigen_result")
    known = normalise_antigens(cleaned)
    return tuple(name for name in ANTIGEN_ORDER if name in known)


def validate_phenotype(phenotype: DonorPhenotype) -> DonorPhenotype:
    """Normalise a phenotype, refusing inconsistent typing."""
    require_aware(phenotype.tested_at)
    donor_id = require_text(phenotype.donor_id, "donor_id",
                            message="donor id must not be blank")
    negative = _checked_results(phenotype.negative_antigens)
    positive = _checked_results(phenotype.positive_antigens)
    overlap = sorted(set(negative) & set(positive))
    if overlap:
        reject(f"antigen(s) {overlap} cannot be both negative and positive",
               "antigen_result_conflict")
    if not negative and not positive and not phenotype.bombay:
        reject("a phenotype needs at least one antigen result or the Bombay marker",
               "phenotype_without_results")
    return replace(phenotype, donor_id=donor_id, negative_antigens=negative,
                   positive_antigens=positive, notes=phenotype.notes.strip())


@dataclass(frozen=True)
class PhenotypeCompleteness:
    """How much of the known-antigen panel has been typed."""

    typed: int
    total: int
    missing: tuple[str, ...]

    @property
    def percent(self) -> float:
        return round(100.0 * self.typed / self.total, 1)

    @property
    def complete(self) -> bool:
        return not self.missing


def phenotype_completeness(phenotype: DonorPhenotype) -> PhenotypeCompleteness:
    typed = set(phenotype.typed_antigens)
    missing = tuple(name for name in ANTIGEN_ORDER if name not in typed)
    return PhenotypeCompleteness(typed=len(typed), total=len(KNOWN_ANTIGENS), missing=missing)


def matches_antigen_requirements(phenotype: DonorPhenotype, required: tuple[str, ...]) -> bool:
    """True when every required antigen is typed negative on this donor.

    Untyped antigens never match: recruitment for a patient with an
    antibody needs a tested absence, not an absence of testing.
    """
    return set(normalise_antigens(required)) <= set(phenotype.negative_antigens)
