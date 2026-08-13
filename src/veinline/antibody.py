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
from fractions import Fraction
from math import comb

from veinline import validation
from veinline.failures import reject
from veinline.records import Noted, Reasoned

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
    return validation.normalise_names(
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


class ScreenResult(validation.ParseableEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    INCONCLUSIVE = "inconclusive"


class CaseStatus(validation.ParseableEnum):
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
    return validation.cleaned_record(case, case_id=validation.require_identifier,
                          patient_ref=validation.require_identifier,
                          sample_id=validation.require_identifier)


def move_case(case: InvestigationCase, target: CaseStatus, *,
              on: date) -> InvestigationCase:
    """Move a case along its status machine, stamping final states."""
    checked = validate_case(case)
    moved = validation.transitioned(checked, target, CASE_TRANSITIONS, entity="antibody_case")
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
    return validation.require_int_range(grade, field, minimum=0, maximum=MAX_GRADE,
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
    return validation.cleaned_record(cell, case_id=validation.require_identifier,
                          cell_id=validation.require_identifier,
                          homozygous_antigens=homozygous,
                          heterozygous_antigens=heterozygous)


class Verdict(validation.ParseableEnum):
    """Standing of one specificity against the panel as recorded."""

    IDENTIFIED = "identified"
    PROBABLE = "probable"
    POSSIBLE = "possible"
    RULED_OUT = "ruled_out"
    UNEXCLUDED = "unexcluded"


@dataclass(frozen=True)
class SpecificityEvidence:
    """The 2x2 table for one specificity and what it proves.

    Counts split panel cells by antigen presence and reactivity.
    ``p_value`` is the one-sided Fisher exact probability of a table
    at least this concordant arising by chance, kept as an exact
    fraction; ``rule_out_cells`` names the non-reactive cells that
    exclude the specificity under the dosage rule.
    """

    antigen: str
    reactive_positive: int
    nonreactive_positive: int
    reactive_negative: int
    nonreactive_negative: int
    rule_out_cells: tuple[str, ...]
    p_value: Fraction
    dosage_effect: bool

    @property
    def specificity(self) -> str:
        return specificity_name(self.antigen)

    @property
    def ruled_out(self) -> bool:
        return bool(self.rule_out_cells)

    @property
    def perfect(self) -> bool:
        """Every positive cell reacts and no negative cell does."""
        return (self.reactive_positive > 0 and not self.nonreactive_positive
                and not self.reactive_negative)

    @property
    def meets_three_plus_three(self) -> bool:
        return (self.reactive_positive >= IDENTIFICATION_MINIMUM
                and self.nonreactive_negative >= IDENTIFICATION_MINIMUM)

    @property
    def verdict(self) -> Verdict:
        if self.ruled_out:
            return Verdict.RULED_OUT
        if self.perfect and self.meets_three_plus_three:
            return Verdict.IDENTIFIED
        if self.perfect:
            return Verdict.PROBABLE
        if self.reactive_positive:
            return Verdict.POSSIBLE
        return Verdict.UNEXCLUDED


def fisher_exact_p(reactive_positive: int, nonreactive_positive: int,
                   reactive_negative: int,
                   nonreactive_negative: int) -> Fraction:
    """One-sided Fisher exact p for the concordance of a 2x2 table.

    With both margins fixed, the reactive-positive count is
    hypergeometric; p is the exact probability of that count or a
    more concordant one. The 3+3 boundary table (3, 0, 0, 3) gives
    exactly 1/20.
    """
    positive = reactive_positive + nonreactive_positive
    negative = reactive_negative + nonreactive_negative
    reactive = reactive_positive + reactive_negative
    total = positive + negative
    if not total or not reactive or reactive == total:
        return Fraction(1)
    numerator = sum(
        comb(positive, count) * comb(negative, reactive - count)
        for count in range(reactive_positive, min(positive, reactive) + 1)
        if 0 <= reactive - count <= negative)
    return Fraction(numerator, comb(total, reactive))


def _excludes(cell: PanelCell, antigen: str) -> bool:
    """Whether a non-reactive cell excludes ``antigen``.

    Dosage-sensitive specificities need a double-dose cell; the rest
    are excluded by any antigen-positive non-reactive cell.
    """
    if cell.reactive:
        return False
    dose = cell.dose(antigen)
    return dose > 1 if antigen in DOSAGE_SENSITIVE else dose >= 1


def _evidence(antigen: str, cells: tuple[PanelCell, ...]) -> SpecificityEvidence:
    counts = [0, 0, 0, 0]
    rule_out: list[str] = []
    homozygous_grades: list[int] = []
    heterozygous_grades: list[int] = []
    for cell in cells:
        dose = cell.dose(antigen)
        counts[(0 if dose else 2) + (0 if cell.reactive else 1)] += 1
        if _excludes(cell, antigen):
            rule_out.append(cell.cell_id)
        if dose > 1:
            homozygous_grades.append(cell.grade)
        elif dose == 1:
            heterozygous_grades.append(cell.grade)
    # Dosage shows as double-dose cells reacting strictly more
    # strongly than every single-dose cell.
    dosage = bool(homozygous_grades and heterozygous_grades
                  and min(homozygous_grades) > max(heterozygous_grades))
    return SpecificityEvidence(
        antigen=antigen, reactive_positive=counts[0],
        nonreactive_positive=counts[1], reactive_negative=counts[2],
        nonreactive_negative=counts[3], rule_out_cells=tuple(rule_out),
        p_value=fisher_exact_p(*counts), dosage_effect=dosage)


@dataclass(frozen=True)
class PanelAnalysis(Reasoned):
    """What the panel proves, excludes, and leaves open.

    ``candidates`` are the specificities still standing that explain
    at least one reactive cell; ``unexcluded`` also counts those with
    no reactive positive cell, which the panel simply never tested
    against a reaction. ``unexplained_cells`` are reactive cells no
    candidate accounts for -- a second antibody, or a specificity
    off the panel.
    """

    evidence: tuple[SpecificityEvidence, ...]
    ruled_out: tuple[str, ...]
    candidates: tuple[str, ...]
    unexcluded: tuple[str, ...]
    identified: tuple[str, ...]
    probable: tuple[str, ...]
    unexplained_cells: tuple[str, ...]
    reactive_cells: int
    total_cells: int

    def evidence_for(self, antigen: str) -> SpecificityEvidence:
        (checked,) = normalise_antigens((antigen,))
        return next(item for item in self.evidence if item.antigen == checked)


def analyse_panel(cells: tuple[PanelCell, ...]) -> PanelAnalysis:
    """Rule out, rank and identify specificities from panel cells."""
    checked = tuple(validate_cell(cell) for cell in cells)
    seen: set[str] = set()
    for cell in checked:
        if cell.cell_id in seen:
            reject(f"panel cell {cell.cell_id} recorded twice",
                   "duplicate_panel_cell")
        seen.add(cell.cell_id)
    evidence = tuple(_evidence(antigen, checked) for antigen in ANTIGEN_ORDER)
    by_verdict = {verdict: tuple(item.antigen for item in evidence
                                 if item.verdict is verdict)
                  for verdict in Verdict}
    candidates = tuple(item.antigen for item in evidence
                       if item.verdict in {Verdict.IDENTIFIED,
                                           Verdict.PROBABLE,
                                           Verdict.POSSIBLE})
    unexplained = tuple(
        cell.cell_id for cell in checked if cell.reactive
        and not any(cell.dose(antigen) for antigen in candidates))
    reasons: list[str] = []
    if not checked:
        reasons.append("panel_empty")
    if checked and not any(cell.reactive for cell in checked):
        reasons.append("panel_nonreactive")
    if unexplained:
        reasons.append("unexplained_reactive_cells")
    if any(cell.enzyme_grade and not cell.reactive for cell in checked):
        reasons.append("enzyme_only_reactivity")
    if any(cell.reactive and cell.enzyme_grade == 0
           and any(cell.dose(antigen) for antigen in candidates
                   if antigen in ENZYME_DESTROYED)
           for cell in checked):
        reasons.append("enzyme_destroyed_pattern")
    if len(by_verdict[Verdict.IDENTIFIED]) > 1:
        reasons.append("multiple_antibodies_identified")
    return PanelAnalysis(
        evidence=evidence, ruled_out=by_verdict[Verdict.RULED_OUT],
        candidates=candidates,
        unexcluded=tuple(item.antigen for item in evidence
                         if not item.ruled_out),
        identified=by_verdict[Verdict.IDENTIFIED],
        probable=by_verdict[Verdict.PROBABLE],
        unexplained_cells=unexplained,
        reactive_cells=sum(cell.reactive for cell in checked),
        total_cells=len(checked), reason_codes=tuple(reasons))


@dataclass(frozen=True)
class Conclusion(Noted):
    """The signed-off answer for one case.

    ``antigen_negative_required`` is derived, never asserted: the
    clinically significant specificities among those concluded.
    """

    case_id: str
    specificities: tuple[str, ...]
    clinically_significant: bool
    antigen_negative_required: tuple[str, ...]
    concluded_on: date
    actor: str = ""


def build_conclusion(case: InvestigationCase, specificities: tuple[str, ...],
                     *, on: date, actor: str = "", notes: str = "") -> Conclusion:
    """Conclude a case, deriving significance and unit requirements."""
    checked = validate_case(case)
    if on < checked.opened_on:
        reject("conclusion precedes the investigation opening",
               "antibody_concluded_before_opened")
    named = normalise_antigens(specificities)
    required = tuple(name for name in named if name not in INSIGNIFICANT)
    return Conclusion(case_id=checked.case_id, specificities=named,
                      clinically_significant=bool(required),
                      antigen_negative_required=required, concluded_on=on,
                      actor=actor.strip(), notes=notes.strip())


@dataclass(frozen=True)
class HistoricalAntibody(Noted):
    """A specificity on the patient's permanent record.

    Evanescence means a later negative screen never deletes this row:
    antigen-negative units remain required however quiet the current
    sample looks.
    """

    history_id: str
    patient_ref: str
    specificity: str
    first_identified_on: date
    source_case_id: str = ""
    clinically_significant: bool = True
    actor: str = ""


def validate_history(record: HistoricalAntibody) -> HistoricalAntibody:
    (specificity,) = normalise_antigens((record.specificity,))
    return validation.cleaned_record(record, history_id=validation.require_identifier,
                          patient_ref=validation.require_identifier,
                          specificity=specificity)
