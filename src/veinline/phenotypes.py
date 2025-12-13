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

from veinline.blood import BloodGroup
from veinline.failures import reject
from veinline.orders import KNOWN_ANTIGENS, normalise_antigens
from veinline.records import Noted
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
class DonorPhenotype(Noted):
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


def _percent(part: int, whole: int) -> float:
    """One-decimal percentage; an empty base is 0%, never a division error."""
    return round(100.0 * part / whole, 1) if whole else 0.0


@dataclass(frozen=True)
class PhenotypeCompleteness:
    """How much of the known-antigen panel has been typed."""

    typed: int
    total: int
    missing: tuple[str, ...]

    @property
    def percent(self) -> float:
        return _percent(self.typed, self.total)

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


# A donor negative for this many panel antigens is registry-worthy on
# breadth alone, whatever the particular combination: such donors can
# cover patients with several antibodies at once.
EXTENSIVE_NEGATIVE_COUNT = 5


@dataclass(frozen=True)
class RareRule:
    """One documented rare-donor rule over tested-negative antigens.

    ``required`` antigens must all be negative; when ``any_of`` is
    given, at least one of those must be negative as well. Untyped
    antigens satisfy neither part.
    """

    code: str
    label: str
    required: frozenset[str]
    any_of: frozenset[str] = frozenset()

    def matches(self, negative: frozenset[str]) -> bool:
        return self.required <= negative and (not self.any_of or bool(self.any_of & negative))


# The registry rules, in reporting order. Double-negative Duffy, Kidd,
# and MNS phenotypes are the classic rare combinations; K-negative
# paired with a negative Rh antigen (c or E) is the multiply-negative
# combination hospitals most often request. Bombay is classified from
# its explicit marker, before these rules.
RARE_RULES = (
    RareRule("fy_a_b_negative", "Fy(a-b-)", frozenset({"Fya", "Fyb"})),
    RareRule("jk_a_b_negative", "Jk(a-b-)", frozenset({"Jka", "Jkb"})),
    RareRule("s_s_negative", "S-s-", frozenset({"S", "s"})),
    RareRule("k_negative_rh_pattern", "K-negative with c- or E-",
             frozenset({"K"}), frozenset({"c", "E"})),
)

BOMBAY_CODE, BOMBAY_LABEL = "bombay", "Bombay (Oh)"
EXTENSIVE_CODE = "multiple_antigen_negative"
EXTENSIVE_LABEL = f"{EXTENSIVE_NEGATIVE_COUNT}+ antigens negative"


@dataclass(frozen=True)
class RareClassification:
    """Whether a phenotype belongs on the rare-donor registry, and why."""

    reasons: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()

    @property
    def is_rare(self) -> bool:
        return bool(self.reasons)


def classify_rare(phenotype: DonorPhenotype) -> RareClassification:
    """Apply the registry rules to one phenotype, in reporting order."""
    negative = frozenset(phenotype.negative_antigens)
    found = [(BOMBAY_CODE, BOMBAY_LABEL)] if phenotype.bombay else []
    found += [(rule.code, rule.label) for rule in RARE_RULES if rule.matches(negative)]
    if len(negative) >= EXTENSIVE_NEGATIVE_COUNT:
        found.append((EXTENSIVE_CODE, EXTENSIVE_LABEL))
    return RareClassification(reasons=tuple(code for code, _ in found),
                              labels=tuple(label for _, label in found))


@dataclass(frozen=True)
class DonorSnapshotEntry:
    """A donor beside a typing snapshot, as list views show them.

    ``active`` means recruitable today: not permanently deferred and
    not inside a temporary deferral. Registry listings may include
    inactive donors (their typing still matters when they return);
    recruitment matches never do.
    """

    donor_id: str
    blood_group: BloodGroup
    active: bool


@dataclass(frozen=True, kw_only=True)
class PhenotypedDonor(DonorSnapshotEntry):
    """A donor with their phenotype and rare-donor classification."""

    phenotype: DonorPhenotype
    classification: RareClassification


@dataclass(frozen=True)
class AntigenCoverage:
    """Typing coverage for one antigen across the active donor base."""

    antigen: str
    typed_donors: int
    negative_donors: int
    active_donors: int

    @property
    def percent_typed(self) -> float:
        return _percent(self.typed_donors, self.active_donors)


@dataclass(frozen=True)
class PhenotypeCoverage:
    """How far phenotyping has reached into the active donor base."""

    active_donors: int
    typed_donors: int
    rare_donors: int
    by_antigen: tuple[AntigenCoverage, ...]

    @property
    def percent(self) -> float:
        """Share of active donors with any recorded phenotype."""
        return _percent(self.typed_donors, self.active_donors)
