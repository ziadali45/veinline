"""Red-cell antibody investigation: screen, panel, identification.

A positive antibody screen opens an investigation against one sample.
The identification panel is a set of reagent cells whose antigen
profile is known cell by cell, including zygosity: a cell may carry an
antigen in double dose (homozygous), single dose (heterozygous), or
not at all. Exclusion ("ruling out") is where zygosity bites. Some
antibodies show dosage -- they react more weakly, or not at all, with
single-dose cells -- so for the Kidd, Duffy and MNS systems a
non-reactive cell only excludes the specificity when it carries the
antigen in double dose. For the other systems any antigen-positive
non-reactive cell excludes. A heterozygous non-reactive cell never
excludes a dosage-sensitive specificity, however tidy the rest of the
panel looks; that is exactly how anti-Jka gets missed.

Identification is the converse discipline: a specificity is positively
identified only when every antigen-positive cell reacts, every
antigen-negative cell does not, and the counts satisfy the 3+3 rule
(at least three reactive antigen-positive and three non-reactive
antigen-negative cells, a Fisher exact p of at most 1/20). A perfect
pattern short of 3+3 is probable, not identified.

Once a clinically significant antibody has been identified it is part
of the patient's history for good. Antibodies evanesce: a later screen
may be negative while memory B cells remain, and re-exposure can still
provoke a delayed haemolytic reaction. The historical record therefore
persists independently of any later screen result, and antigen-
negative units stay required.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    normalise_names,
    require_identifier,
    require_int_range,
    transitioned,
)

# Panel antigens in reporting order: Rh, Kell, Duffy, Kidd, MNS,
# P, Lewis, Lutheran and Xg, as printed on a commercial panel sheet.
ANTIGEN_ORDER = (
    "D", "C", "c", "E", "e", "Cw", "K", "k", "Kpa", "Fya", "Fyb",
    "Jka", "Jkb", "S", "s", "M", "N", "P1", "Lea", "Leb", "Lua",
    "Lub", "Xga",
)
ANTIGENS = frozenset(ANTIGEN_ORDER)
# Systems whose antibodies characteristically show dosage: exclusion
# needs a double-dose (homozygous) non-reactive cell.
DOSAGE_SENSITIVE = frozenset({"Fya", "Fyb", "Jka", "Jkb", "S", "s", "M", "N"})
# Specificities that are usually clinically insignificant (cold-reacting
# or not associated with haemolysis); everything else on the panel is
# treated as significant and drives an antigen-negative requirement.
INSIGNIFICANT = frozenset({"P1", "Lea", "Leb", "Lua", "M", "N"})
# Enzymes (papain/ficin) destroy or weaken these antigens, so an enzyme
# phase that goes quiet where the antiglobulin phase reacted points at
# them; Rh and Kidd reactions are typically enhanced instead.
ENZYME_DESTROYED = frozenset({"Fya", "Fyb", "S", "s", "M", "N", "Xga"})
MAX_GRADE = 4
# The 3+3 rule: three reactive antigen-positive cells and three
# non-reactive antigen-negative cells give p <= 1/20 by Fisher exact.
IDENTIFICATION_MINIMUM = 3


def normalise_antigens(names: tuple[str, ...]) -> tuple[str, ...]:
    """Validate panel antigen names, returned in reporting order."""
    return normalise_names(
        names, ANTIGENS, label="antigen", unknown_code="unknown_antigen",
        duplicate_message="antigens must not repeat within one profile",
        duplicate_code="duplicate_antigen", order=ANTIGEN_ORDER)


def is_clinically_significant(antigen: str) -> bool:
    """Whether anti-<antigen> ordinarily requires antigen-negative units."""
    (checked,) = normalise_antigens((antigen,))
    return checked not in INSIGNIFICANT


def specificity_name(antigen: str) -> str:
    """The antibody name for an antigen: ``K`` reads ``anti-K``."""
    (checked,) = normalise_antigens((antigen,))
    return f"anti-{checked}"


class ScreenResult(ParseableEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    INCONCLUSIVE = "inconclusive"


class CaseStatus(ParseableEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    CONCLUDED = "concluded"
    INCONCLUSIVE = "inconclusive"
    CLOSED = "closed"
    CANCELLED = "cancelled"

    @property
    def accepts_cells(self) -> bool:
        return self in {CaseStatus.OPEN, CaseStatus.INVESTIGATING}

    @property
    def is_final(self) -> bool:
        return self in {CaseStatus.CLOSED, CaseStatus.CANCELLED}


# A case is worked, then concluded or left inconclusive, then closed.
# Nothing leaves closed or cancelled: a new sample opens a new case,
# so the history of one investigation is never rewritten.
CASE_TRANSITIONS: dict[CaseStatus, frozenset[CaseStatus]] = {
    CaseStatus.OPEN: frozenset({CaseStatus.INVESTIGATING, CaseStatus.CONCLUDED,
                                CaseStatus.INCONCLUSIVE, CaseStatus.CANCELLED}),
    CaseStatus.INVESTIGATING: frozenset({CaseStatus.CONCLUDED,
                                         CaseStatus.INCONCLUSIVE,
                                         CaseStatus.CANCELLED}),
    CaseStatus.CONCLUDED: frozenset({CaseStatus.CLOSED}),
    CaseStatus.INCONCLUSIVE: frozenset({CaseStatus.INVESTIGATING,
                                        CaseStatus.CLOSED}),
    CaseStatus.CLOSED: frozenset(),
    CaseStatus.CANCELLED: frozenset(),
}


@dataclass(frozen=True)
class InvestigationCase(Noted):
    """One antibody investigation opened against one patient sample."""

    case_id: str
    patient_ref: str
    sample_id: str
    screen_result: ScreenResult
    opened_on: date
    status: CaseStatus = CaseStatus.OPEN
    closed_on: date | None = None
    actor: str = ""


def validate_case(case: InvestigationCase) -> InvestigationCase:
    if case.closed_on is not None and case.closed_on < case.opened_on:
        reject("closed_on precedes the investigation opening",
               "antibody_closed_before_opened")
    if case.status.is_final and case.closed_on is None:
        reject("a closed or cancelled case needs its closing date",
               "antibody_closed_on_required")
    return cleaned_record(case, case_id=require_identifier,
                          patient_ref=require_identifier,
                          sample_id=require_identifier)


def move_case(case: InvestigationCase, target: CaseStatus, *,
              on: date) -> InvestigationCase:
    """Move a case along its status machine, stamping final states."""
    checked = validate_case(case)
    moved = transitioned(checked, target, CASE_TRANSITIONS, entity="antibody_case")
    if target.is_final:
        if on < checked.opened_on:
            reject("closing date precedes the investigation opening",
                   "antibody_closed_before_opened")
        return replace(moved, closed_on=on)
    return moved


@dataclass(frozen=True)
class PanelCell(Noted):
    """One reagent panel cell: antigen doses and reaction grades.

    ``homozygous_antigens`` are carried in double dose and
    ``heterozygous_antigens`` in single dose; an antigen in neither
    list is absent. ``grade`` is the antiglobulin-phase reaction
    (0 to 4, the ``+`` of the bench record); ``enzyme_grade`` is the
    enzyme-phase reaction when one was run.
    """

    case_id: str
    cell_id: str
    homozygous_antigens: tuple[str, ...] = ()
    heterozygous_antigens: tuple[str, ...] = ()
    grade: int = 0
    enzyme_grade: int | None = None
    actor: str = ""

    def dose(self, antigen: str) -> int:
        """Copies of ``antigen`` this cell carries: 0, 1 or 2."""
        if antigen in self.homozygous_antigens:
            return 2
        return 1 if antigen in self.heterozygous_antigens else 0

    @property
    def reactive(self) -> bool:
        return self.grade > 0


def _checked_grade(grade: int, field: str) -> int:
    return require_int_range(grade, field, minimum=0, maximum=MAX_GRADE,
                             code="antibody_grade_out_of_range")


def validate_cell(cell: PanelCell) -> PanelCell:
    homozygous = normalise_antigens(cell.homozygous_antigens)
    heterozygous = normalise_antigens(cell.heterozygous_antigens)
    overlap = [name for name in homozygous if name in heterozygous]
    if overlap:
        reject(f"antigen(s) {overlap} cannot be both homozygous and "
               "heterozygous on one cell", "antibody_dose_conflict")
    if not homozygous and not heterozygous:
        reject("a panel cell needs an antigen profile",
               "antibody_cell_profile_empty")
    _checked_grade(cell.grade, "grade")
    if cell.enzyme_grade is not None:
        _checked_grade(cell.enzyme_grade, "enzyme_grade")
    return cleaned_record(cell, case_id=require_identifier,
                          cell_id=require_identifier,
                          homozygous_antigens=homozygous,
                          heterozygous_antigens=heterozygous)
