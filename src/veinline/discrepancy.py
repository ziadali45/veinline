"""ABO/Rh discrepancy resolution: forward and reverse grouping disagree.

Forward (cell) grouping tests the patient's red cells against anti-A,
anti-B, anti-D, anti-A1 lectin and anti-A,B; reverse (serum) grouping
tests plasma against A1, B and O reagent cells.  The two must mirror:
a group A patient carries A antigen and anti-B, group O neither
antigen and both antibodies.  When they do not mirror, no group is
assigned on a guess -- the pattern is classified (missing or weak
antigen, missing or weak antibody, an extra reaction, mixed field),
likely causes are ranked by rule, and resolution steps are ordered
from the cheap bench checks to genotyping referral.  A group is
assigned only once the discrepancy is resolved by a recorded step, or
when a historical group and a clean, strong forward group agree.
While unresolved, red cells are group O and plasma group AB: the
components that cannot harm whichever group the patient proves to be.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from veinline.blood import AboGroup, BloodGroup
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    normalise_codes,
    require_identifier,
    require_int_range,
    transitioned,
)

# Reaction names in bench order; mixed-field flags cite these names.
REACTIONS = ("anti_a", "anti_b", "anti_d", "anti_a1", "anti_ab",
             "a1_cells", "b_cells", "o_cells", "autocontrol")
MAX_GRADE, STRONG, ELDERLY = 4, 3, 65
SLA_HOURS = {"urgent": 4, "routine": 24}


class Priority(ParseableEnum):
    URGENT = "urgent"
    ROUTINE = "routine"


class CaseStatus(ParseableEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    CLOSED = "closed"
    CANCELLED = "cancelled"

    @property
    def accepts_steps(self) -> bool:
        return self in {CaseStatus.OPEN, CaseStatus.INVESTIGATING}

    @property
    def is_final(self) -> bool:
        return self in {CaseStatus.CLOSED, CaseStatus.CANCELLED}


TRANSITIONS: dict[CaseStatus, frozenset[CaseStatus]] = {
    CaseStatus.OPEN: frozenset({CaseStatus.INVESTIGATING, CaseStatus.RESOLVED,
                                CaseStatus.CANCELLED}),
    CaseStatus.INVESTIGATING: frozenset({CaseStatus.RESOLVED, CaseStatus.CANCELLED}),
    CaseStatus.RESOLVED: frozenset({CaseStatus.CLOSED}),
    CaseStatus.CLOSED: frozenset(), CaseStatus.CANCELLED: frozenset()}


class Pattern(ParseableEnum):
    CONCORDANT = "concordant"
    MISSING_ANTIGEN = "missing_antigen"
    WEAK_ANTIGEN = "weak_antigen"
    MISSING_ANTIBODY = "missing_antibody"
    WEAK_ANTIBODY = "weak_antibody"
    EXTRA_REACTION = "extra_reaction"
    MIXED_FIELD = "mixed_field"


class Cause(ParseableEnum):
    SUBGROUP = "subgroup"
    ACQUIRED_B = "acquired_b"
    COLD_AUTOANTIBODY = "cold_autoantibody"
    ROULEAUX = "rouleaux"
    RECENT_TRANSFUSION = "recent_transfusion_chimerism"
    HSCT = "hsct_chimerism"
    HYPOGAMMAGLOBULINAEMIA = "hypogammaglobulinaemia"
    AGE_RELATED = "age_related_antibody_loss"
    RHD_VARIANT = "rhd_variant"
    BOMBAY = "bombay_phenotype"


class StepKind(ParseableEnum):
    HISTORICAL_CHECK = "historical_group_check"
    REPEAT_WASHED = "repeat_washed_cells"
    ROOM_TEMPERATURE = "room_temperature_incubation"
    LECTIN_A1 = "lectin_anti_a1"
    LECTIN_H = "lectin_anti_h"
    SECRETOR_SALIVA = "secretor_saliva"
    GENOTYPING = "genotyping_referral"


# Bench order: records and a washed repeat first, lectins and saliva
# next, genotyping last because it leaves the laboratory.
STEP_ORDER = tuple(StepKind)


class Finding(ParseableEnum):
    CONCORDANT_REPEAT = "concordant_repeat"
    SUBGROUP_CONFIRMED = "subgroup_confirmed"
    ACQUIRED_B_CONFIRMED = "acquired_b_confirmed"
    COLD_CONFIRMED = "cold_autoantibody_confirmed"
    ROULEAUX_CONFIRMED = "rouleaux_confirmed"
    CHIMERISM_CONFIRMED = "chimerism_confirmed"
    DEFICIENCY_CONFIRMED = "antibody_deficiency_confirmed"
    HISTORICAL_CONFIRMED = "historical_confirmed"
    GENOTYPE_CONFIRMED = "genotype_confirmed"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class DiscrepancyCase(Noted):
    """One discrepant grouping: every grade, context and standing.

    Forward grades are ``anti_a``..``anti_ab``; reverse grades are the
    reagent-cell reactions.  ``mixed_field`` names reactions showing
    two cell populations.  Context flags are the history that ranks
    causes; they never assign a group by themselves.
    """

    case_id: str
    patient_ref: str
    sample_id: str
    opened_at: datetime
    age_years: int
    anti_a: int
    anti_b: int
    anti_d: int
    anti_a1: int
    anti_ab: int
    a1_cells: int
    b_cells: int
    o_cells: int
    autocontrol: int = 0
    priority: Priority = Priority.ROUTINE
    status: CaseStatus = CaseStatus.OPEN
    historical_group: BloodGroup | None = None
    mixed_field: tuple[str, ...] = ()
    recent_transfusion: bool = False
    hsct: bool = False
    hypogammaglobulinaemia: bool = False
    paraproteinaemia: bool = False
    sepsis_or_malignancy: bool = False
    assigned_group: BloodGroup | None = None
    resolution_basis: str = ""
    resolved_at: datetime | None = None
    closed_at: datetime | None = None
    actor: str = ""

    def grade(self, reaction: str) -> int:
        return int(getattr(self, reaction))

    @property
    def forward_abo(self) -> AboGroup:
        return _abo(bool(self.anti_a), bool(self.anti_b))

    @property
    def reverse_abo(self) -> AboGroup:
        # A1 cells react with anti-A (B/O patients), B cells with anti-B.
        return _abo(not self.a1_cells, not self.b_cells)

    @property
    def sla_due_at(self) -> datetime:
        return self.opened_at + timedelta(hours=SLA_HOURS[self.priority.value])


def _abo(has_a: bool, has_b: bool) -> AboGroup:
    return {(True, True): AboGroup.AB, (True, False): AboGroup.A,
            (False, True): AboGroup.B, (False, False): AboGroup.O}[(has_a, has_b)]


def validate_case(case: DiscrepancyCase) -> DiscrepancyCase:
    for name in REACTIONS:
        require_int_range(case.grade(name), name, minimum=0, maximum=MAX_GRADE,
                          code="discrepancy_grade_out_of_range")
    require_int_range(case.age_years, "age_years", minimum=0, maximum=130,
                      code="discrepancy_age_out_of_range")
    mixed = normalise_codes(case.mixed_field, frozenset(REACTIONS), "reaction")
    for name in mixed:
        if not case.grade(name):
            reject(f"mixed field in {name} needs a reaction to be mixed",
                   "discrepancy_mixed_field_without_reaction")
    if case.resolved_at is not None and case.resolved_at < case.opened_at:
        reject("resolved_at precedes the case opening", "discrepancy_resolved_before_opened")
    if case.closed_at is not None and case.closed_at < case.opened_at:
        reject("closed_at precedes the case opening", "discrepancy_closed_before_opened")
    if case.status in {CaseStatus.RESOLVED, CaseStatus.CLOSED} and (
            case.assigned_group is None or case.resolved_at is None):
        reject("a resolved case needs its assigned group and moment",
               "discrepancy_resolution_incomplete")
    if case.status.is_final and case.closed_at is None:
        reject("a final case needs its closing moment", "discrepancy_closed_at_required")
    return cleaned_record(case, case_id=require_identifier,
                          patient_ref=require_identifier, sample_id=require_identifier,
                          mixed_field=mixed, resolution_basis=case.resolution_basis.strip())


def move_case(case: DiscrepancyCase, target: CaseStatus, *, at: datetime) -> DiscrepancyCase:
    """Move along the status machine, stamping final states."""
    checked = validate_case(case)
    if at < checked.opened_at:
        reject("status moment precedes the case opening", "discrepancy_moved_before_opened")
    moved = transitioned(checked, target, TRANSITIONS, entity="discrepancy_case")
    return replace(moved, closed_at=at) if target.is_final else moved


@dataclass(frozen=True)
class ResolutionStep(Noted):
    """One ordered resolution step and what it found."""

    step_id: str
    case_id: str
    kind: StepKind
    finding: Finding
    performed_at: datetime
    suggested_group: BloodGroup | None = None
    actor: str = ""


def validate_step(step: ResolutionStep) -> ResolutionStep:
    if step.finding is Finding.INCONCLUSIVE and step.suggested_group is not None:
        reject("an inconclusive step cannot suggest a group",
               "discrepancy_inconclusive_suggests_group")
    return cleaned_record(step, step_id=require_identifier, case_id=require_identifier)


@dataclass(frozen=True)
class CauseAssessment:
    cause: Cause
    score: int
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class ComponentSelection:
    """What may be issued now, assigned group or safe default."""

    red_cell_group: str
    plasma_group: str
    platelet_group: str
    basis: str


@dataclass(frozen=True)
class SlaAssessment:
    due_at: datetime
    state: str  # within, breached, met, missed, cancelled
    remaining_minutes: int

    @property
    def breached(self) -> bool:
        return self.state in {"breached", "missed"}


@dataclass(frozen=True)
class Analysis(Reasoned):
    """Classification, ranked causes, next steps and the verdict."""

    forward_abo: AboGroup
    reverse_abo: AboGroup
    candidate_abo: AboGroup
    patterns: tuple[Pattern, ...]
    anomalies: tuple[str, ...]
    causes: tuple[CauseAssessment, ...]
    recommended_steps: tuple[StepKind, ...]
    assigned_group: BloodGroup | None
    assignment_basis: str
    components: ComponentSelection

    @property
    def resolved(self) -> bool:
        return self.assigned_group is not None


def _anomalies(case: DiscrepancyCase, abo: AboGroup) -> list[tuple[Pattern, str, int]]:
    """Every way the grades depart from ``abo``, with a severity weight."""
    found: list[tuple[Pattern, str, int]] = []
    for antigen, field in (("a", "anti_a"), ("b", "anti_b")):
        grade, expected = case.grade(field), antigen.upper() in abo.antigens
        if expected and not grade:
            found.append((Pattern.MISSING_ANTIGEN, f"missing_{field}", 3))
        elif expected and grade < STRONG:
            found.append((Pattern.WEAK_ANTIGEN, f"weak_{field}", 2))
        elif not expected and grade:
            found.append((Pattern.EXTRA_REACTION, f"extra_{field}", grade))
    for antibody, field in (("a", "a1_cells"), ("b", "b_cells")):
        grade, expected = case.grade(field), antibody.upper() in abo.antibodies
        if expected and not grade:
            found.append((Pattern.MISSING_ANTIBODY, f"missing_anti_{antibody}_antibody", 3))
        elif expected and grade == 1:
            found.append((Pattern.WEAK_ANTIBODY, f"weak_anti_{antibody}_antibody", 1))
        elif not expected and grade:
            found.append((Pattern.EXTRA_REACTION, f"extra_anti_{antibody}_antibody", grade))
    # Anti-A,B catches subgroups anti-A/anti-B miss, lightly weighted so
    # the subgroup candidate can still win; O cells and autocontrol
    # should never react in a clean grouping.
    extras = ((abo is AboGroup.O and bool(case.anti_ab), "extra_anti_ab", 1),
              (abo is not AboGroup.O and not case.anti_ab, "missing_anti_ab", 2),
              ("A" not in abo.antigens and bool(case.anti_a1), "extra_anti_a1", case.anti_a1),
              (bool(case.o_cells), "extra_o_cells", 2),
              (bool(case.autocontrol), "extra_autocontrol", 1),
              (0 < case.anti_d < STRONG, "weak_anti_d", 2))
    for present, code, weight in extras:
        if present:
            pattern = Pattern.MISSING_ANTIGEN if code == "missing_anti_ab" else (
                Pattern.WEAK_ANTIGEN if code == "weak_anti_d" else Pattern.EXTRA_REACTION)
            found.append((pattern, code, weight))
    found += [(Pattern.MIXED_FIELD, f"mixed_field_{name}", 2) for name in case.mixed_field]
    return found


def _candidate(case: DiscrepancyCase) -> tuple[AboGroup, list[tuple[Pattern, str, int]]]:
    """The ABO whose expected pattern the grades depart from least.

    A historical group breaks near-ties towards the record; remaining
    ties keep AboGroup order, which prefers the group whose antigens
    are present over one inventing a missing antigen.
    """
    scored = []
    for abo in AboGroup:
        anomalies = _anomalies(case, abo)
        score = sum(weight for _, _, weight in anomalies)
        if case.historical_group is not None and case.historical_group.abo is abo:
            score -= 2
        scored.append((score, abo, anomalies))
    _, abo, anomalies = min(scored, key=lambda item: item[0])
    return abo, anomalies


def _causes(case: DiscrepancyCase, patterns: frozenset[Pattern],
            anomalies: tuple[str, ...]) -> tuple[CauseAssessment, ...]:
    scores: dict[Cause, int] = {}
    reasons: dict[Cause, list[str]] = {}

    def add(cause: Cause, points: int, reason: str) -> None:
        scores[cause] = scores.get(cause, 0) + points
        reasons.setdefault(cause, []).append(reason)

    weak_antibody = bool(patterns & {Pattern.WEAK_ANTIBODY, Pattern.MISSING_ANTIBODY})
    panreactive = bool(case.o_cells or case.autocontrol)
    rules = (
        (bool(patterns & {Pattern.WEAK_ANTIGEN, Pattern.MISSING_ANTIGEN})
         and "weak_anti_d" not in anomalies, Cause.SUBGROUP, 50, "weak_or_missing_antigen"),
        ("weak_anti_d" in anomalies, Cause.RHD_VARIANT, 60, "weak_anti_d"),
        (panreactive, Cause.COLD_AUTOANTIBODY, 45, "o_cells_or_autocontrol_reactive"),
        (panreactive, Cause.ROULEAUX, 30, "panreactivity"),
        (Pattern.EXTRA_REACTION in patterns and case.paraproteinaemia,
         Cause.ROULEAUX, 45, "paraproteinaemia"),
        (case.forward_abo is AboGroup.O and case.o_cells >= STRONG,
         Cause.BOMBAY, 55, "forward_o_with_strong_o_cell_reaction"))
    for present, cause, points, reason in rules:
        if present:
            add(cause, points, reason)
    if case.anti_a >= STRONG and 0 < case.anti_b < STRONG and case.b_cells:
        add(Cause.ACQUIRED_B, 55, "weak_anti_b_with_anti_b_antibody")
        if case.sepsis_or_malignancy:
            add(Cause.ACQUIRED_B, 25, "sepsis_or_malignancy")
    if Pattern.MIXED_FIELD in patterns:
        for flag, cause, reason in ((case.recent_transfusion, Cause.RECENT_TRANSFUSION,
                                     "mixed_field_after_transfusion"),
                                    (case.hsct, Cause.HSCT, "mixed_field_after_hsct")):
            if flag:
                add(cause, 65, reason)
        add(Cause.SUBGROUP, 15, "mixed_field")
    if weak_antibody:
        if case.hypogammaglobulinaemia:
            add(Cause.HYPOGAMMAGLOBULINAEMIA, 65, "weak_antibody_with_deficiency")
        if case.age_years >= ELDERLY or case.age_years == 0:
            add(Cause.AGE_RELATED, 45, "weak_antibody_at_age_extreme")
        add(Cause.HYPOGAMMAGLOBULINAEMIA, 15, "weak_or_missing_antibody")
    ranked = [CauseAssessment(cause, score, tuple(reasons[cause]))
              for cause, score in scores.items()]
    order = {cause: index for index, cause in enumerate(Cause)}
    return tuple(sorted(ranked, key=lambda item: (-item.score, order[item.cause])))


def _steps(case: DiscrepancyCase, patterns: frozenset[Pattern], anomalies: tuple[str, ...],
           done: frozenset[StepKind]) -> tuple[StepKind, ...]:
    if patterns == {Pattern.CONCORDANT}:
        return ()
    wanted = {StepKind.REPEAT_WASHED, StepKind.GENOTYPING}
    if case.historical_group is None:
        wanted.add(StepKind.HISTORICAL_CHECK)
    if patterns & {Pattern.WEAK_ANTIBODY, Pattern.MISSING_ANTIBODY,
                   Pattern.EXTRA_REACTION}:
        wanted.add(StepKind.ROOM_TEMPERATURE)
    if "A" in case.forward_abo.antigens or case.anti_a or case.anti_a1:
        wanted.add(StepKind.LECTIN_A1)
    antigen_work = [code for code in anomalies if code in {
        "weak_anti_a", "weak_anti_b", "missing_anti_a", "missing_anti_b",
        "missing_anti_ab", "extra_anti_ab"}]
    if antigen_work or (case.o_cells and case.forward_abo is AboGroup.O):
        wanted |= {StepKind.LECTIN_H, StepKind.SECRETOR_SALIVA}
    return tuple(kind for kind in STEP_ORDER if kind in wanted and kind not in done)


def _forward_clean(case: DiscrepancyCase) -> bool:
    """Strong expected antigens, silent unexpected ones, no mixed field."""
    if case.mixed_field:
        return False
    abo = case.forward_abo
    grades = {"A": case.anti_a, "B": case.anti_b}
    return all(grade >= STRONG if antigen in abo.antigens else not grade
               for antigen, grade in grades.items())


def _assigned(case: DiscrepancyCase, patterns: tuple[Pattern, ...],
              steps: tuple[ResolutionStep, ...]) -> tuple[BloodGroup | None, str]:
    if case.assigned_group is not None and case.status in {CaseStatus.RESOLVED,
                                                           CaseStatus.CLOSED}:
        return case.assigned_group, case.resolution_basis or "resolved"
    if patterns == (Pattern.CONCORDANT,):
        sign = "+" if case.anti_d >= STRONG else "-"
        return BloodGroup.parse(f"{case.forward_abo.value}{sign}"), "forward_reverse_concordant"
    historical = case.historical_group
    if historical is not None and historical.abo is case.forward_abo and _forward_clean(case):
        rh_agrees = case.anti_d >= STRONG if historical.rh_positive else not case.anti_d
        if rh_agrees:
            return historical, "historical_forward_agreement"
    for step in steps:
        if step.suggested_group is not None and step.finding is not Finding.INCONCLUSIVE:
            return step.suggested_group, f"step_{step.kind.value}"
    return None, "unresolved"


def _components(case: DiscrepancyCase, assigned: BloodGroup | None) -> ComponentSelection:
    if assigned is not None:
        return ComponentSelection(assigned.value, assigned.abo.value,
                                  assigned.abo.value, "assigned_group")
    # Group O red cells carry neither antigen; AB plasma neither
    # antibody.  O-negative while D is weak or absent, O-positive once
    # D is strongly present, to preserve O-negative stock.
    red = "O+" if case.anti_d >= STRONG else "O-"
    return ComponentSelection(red, "AB", "AB", "unresolved_safe_default")


def analyse(case: DiscrepancyCase,
            steps: tuple[ResolutionStep, ...] = ()) -> Analysis:
    """Classify, rank causes, order steps and give the verdict."""
    checked = validate_case(case)
    checked_steps = tuple(validate_step(step) for step in steps)
    candidate, found = _candidate(checked)
    patterns = tuple(dict.fromkeys(pattern for pattern, _, _ in found))
    anomalies = tuple(code for _, code, _ in found)
    if not patterns:
        patterns = (Pattern.CONCORDANT,)
    assigned, basis = _assigned(checked, patterns, checked_steps)
    reasons = () if assigned is not None else ("group_unassigned",)
    if checked.status is CaseStatus.CANCELLED:
        assigned, basis, reasons = None, "cancelled", ("case_cancelled",)
    return Analysis(
        forward_abo=checked.forward_abo, reverse_abo=checked.reverse_abo,
        candidate_abo=candidate, patterns=patterns, anomalies=anomalies,
        causes=_causes(checked, frozenset(patterns), anomalies),
        recommended_steps=() if assigned is not None else _steps(
            checked, frozenset(patterns), anomalies,
            frozenset(step.kind for step in checked_steps)),
        assigned_group=assigned, assignment_basis=basis,
        components=_components(checked, assigned), reason_codes=reasons)


def sla(case: DiscrepancyCase, *, now: datetime) -> SlaAssessment:
    """Standing against the priority clock, from opening to resolution."""
    checked = validate_case(case)
    due = checked.sla_due_at
    if checked.status is CaseStatus.CANCELLED:
        state = "cancelled"
    elif checked.resolved_at is not None:
        state = "met" if checked.resolved_at <= due else "missed"
    else:
        state = "breached" if now > due else "within"
    end = checked.resolved_at or now
    remaining = int((due - end).total_seconds() // 60)
    return SlaAssessment(due_at=due, state=state, remaining_minutes=remaining)
