"""Clinical audit cycles: measure practice against a standard, act, re-audit.

An audit topic names the standard (indication appropriateness, consent,
traceability completeness, wastage, crossmatch-to-transfusion ratio),
the criteria each sampled case is judged on, and the compliance target.
A cycle samples cases from one period, records met / not-met /
not-applicable per criterion, and reports compliance as exact fractions:
not-applicable findings leave the denominator, never count as passes.
Below-target cycles need an action plan (linked to quality CAPA where
one exists) before they close, and a re-audit is a new cycle compared
against its predecessor rather than an edit of history.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from fractions import Fraction

from veinline import validation
from veinline.failures import reject
from veinline.quality import CapaStatus
from veinline.timeutil import require_aware

MAX_CRITERIA = 20
MAX_TARGET_SAMPLE = 10000


class AuditTopicKind(validation.ParseableEnum):
    INDICATION_APPROPRIATENESS = "indication_appropriateness"
    CONSENT = "consent"
    TRACEABILITY_COMPLETENESS = "traceability_completeness"
    WASTAGE = "wastage"
    CROSSMATCH_TO_TRANSFUSION_RATIO = "crossmatch_to_transfusion_ratio"
    OTHER = "other"

    @classmethod
    def parse(cls, text: str) -> AuditTopicKind:
        return validation.parse_enum(cls, text, field="audit_topic_kind")


class SampleSource(validation.ParseableEnum):
    TRANSFUSION_RECORDS = "transfusion_records"
    CROSSMATCH_RECORDS = "crossmatch_records"
    MANUAL_CASES = "manual_cases"

    @classmethod
    def parse(cls, text: str) -> SampleSource:
        return validation.parse_enum(cls, text, field="sample_source")


class CycleStatus(validation.ParseableEnum):
    PLANNED = "planned"
    COLLECTING = "collecting"
    ANALYSING = "analysing"
    ACTION = "action"
    CLOSED = "closed"

    @classmethod
    def parse(cls, text: str) -> CycleStatus:
        return validation.parse_enum(cls, text, field="cycle_status")


# Collection precedes analysis, and analysis precedes action or
# closure: a cycle cannot close straight from collecting with its
# findings unexamined, and a closed cycle never reopens (the re-audit
# is a new cycle pointing back at this one).
CYCLE_TRANSITIONS: dict[CycleStatus, frozenset[CycleStatus]] = {
    CycleStatus.PLANNED: frozenset({CycleStatus.COLLECTING}),
    CycleStatus.COLLECTING: frozenset({CycleStatus.ANALYSING}),
    CycleStatus.ANALYSING: frozenset({CycleStatus.ACTION, CycleStatus.CLOSED}),
    CycleStatus.ACTION: frozenset({CycleStatus.CLOSED}),
    CycleStatus.CLOSED: frozenset(),
}


class CriterionOutcome(validation.ParseableEnum):
    MET = "met"
    NOT_MET = "not_met"
    NOT_APPLICABLE = "not_applicable"

    @classmethod
    def parse(cls, text: str) -> CriterionOutcome:
        return validation.parse_enum(cls, text, field="criterion_outcome")


@dataclass(frozen=True)
class AuditTopic:
    """One auditable standard: criteria cases are judged on, and target."""

    topic_id: str
    kind: AuditTopicKind
    title: str
    standard: str
    target_percent: int
    criteria: tuple[str, ...]

    @property
    def target(self) -> Fraction:
        return Fraction(self.target_percent, 100)


def validate_topic(topic: AuditTopic) -> AuditTopic:
    """Return a normalised topic, refusing an unjudgeable standard."""
    validation.require_int_range(topic.target_percent, "target_percent", minimum=1, maximum=100)
    criteria = tuple(validation.require_identifier(item, "criterion") for item in topic.criteria)
    if not criteria:
        reject("an audit topic needs at least one criterion", "audit_criteria_required")
    if len(criteria) > MAX_CRITERIA:
        reject(f"an audit topic carries at most {MAX_CRITERIA} criteria", "too_many_criteria")
    if len(set(criteria)) != len(criteria):
        reject("audit criteria must not repeat", "duplicate_criterion")
    return replace(topic, topic_id=validation.require_identifier(topic.topic_id, "topic_id"),
                   title=validation.require_text(topic.title, "title"),
                   standard=validation.require_text(topic.standard, "standard"), criteria=criteria)


@dataclass(frozen=True)
class AuditCycle:
    """One pass over a topic: period, sample criteria, lifecycle."""

    cycle_id: str
    topic_id: str
    period_start: date
    period_end: date
    sample_criteria: str
    sample_source: SampleSource
    target_sample_size: int
    lead_auditor: str
    hospital_id: str | None = None
    previous_cycle_id: str | None = None
    status: CycleStatus = CycleStatus.PLANNED
    conclusion: str = ""
    closed_at: datetime | None = None

    @property
    def is_closed(self) -> bool:
        return self.status is CycleStatus.CLOSED

    def transition_to(self, target: CycleStatus) -> AuditCycle:
        validation.ensure_transition(self.status, target, CYCLE_TRANSITIONS, entity="audit_cycle")
        return replace(self, status=target)


def validate_cycle(cycle: AuditCycle) -> AuditCycle:
    """Return a normalised cycle, refusing an incoherent period/state."""
    if cycle.period_end < cycle.period_start:
        reject("period_end must not be before period_start", "audit_period_inverted")
    validation.require_int_range(cycle.target_sample_size, "target_sample_size",
                      minimum=1, maximum=MAX_TARGET_SAMPLE)
    if cycle.previous_cycle_id is not None \
            and cycle.previous_cycle_id.strip() == cycle.cycle_id.strip():
        reject("a cycle cannot be its own predecessor", "audit_cycle_self_predecessor")
    if cycle.is_closed:
        if cycle.closed_at is None:
            reject("a closed cycle records when it closed", "closed_at_required")
        require_aware(cycle.closed_at, message="closed_at must carry a timezone")
        if not cycle.conclusion.strip():
            reject("a closed cycle records its conclusion", "conclusion_required")
    elif cycle.closed_at is not None:
        reject("only a closed cycle carries closed_at", "closed_at_on_open_cycle")
    return replace(cycle, cycle_id=validation.require_identifier(cycle.cycle_id, "cycle_id"),
                   topic_id=validation.require_identifier(cycle.topic_id, "topic_id"),
                   sample_criteria=validation.require_text(cycle.sample_criteria,
                                                           "sample_criteria"),
                   lead_auditor=validation.require_text(cycle.lead_auditor, "lead_auditor"),
                   hospital_id=validation.require_optional_identifier(
                       cycle.hospital_id, "hospital_id"),
                   previous_cycle_id=validation.require_optional_identifier(
                       cycle.previous_cycle_id, "previous_cycle_id"),
                   conclusion=cycle.conclusion.strip())


@dataclass(frozen=True)
class AuditCase:
    """One sampled case; the ref is opaque, like a recipient reference."""

    case_id: str
    cycle_id: str
    case_ref: str
    assessed_by: str
    assessed_at: datetime
    source_record_id: str | None = None
    notes: str = ""


@dataclass(frozen=True)
class AuditFinding:
    """One criterion judged on one case, with its evidence note."""

    case_id: str
    criterion: str
    outcome: CriterionOutcome
    evidence: str = ""


def validate_case(case: AuditCase, findings: tuple[AuditFinding, ...],
                  topic: AuditTopic) -> tuple[AuditCase, tuple[AuditFinding, ...]]:
    """Normalise a case and require every topic criterion judged once."""
    require_aware(case.assessed_at, message="assessed_at must carry a timezone")
    judged = [finding.criterion.strip() for finding in findings]
    if sorted(judged) != sorted(topic.criteria):
        reject(f"findings must judge each criterion of {topic.topic_id} exactly once: "
               + ", ".join(topic.criteria), "audit_findings_incomplete")
    checked_case = replace(
        case, case_id=validation.require_identifier(case.case_id, "case_id"),
        cycle_id=validation.require_identifier(case.cycle_id, "cycle_id"),
        case_ref=validation.require_identifier(case.case_ref, "case_ref"),
        assessed_by=validation.require_text(case.assessed_by, "assessed_by"),
        source_record_id=validation.require_optional_identifier(
             case.source_record_id, "source_record_id"),
        notes=case.notes.strip())
    checked = tuple(replace(finding, case_id=checked_case.case_id,
                            criterion=validation.require_identifier(finding.criterion, "criterion"),
                            evidence=finding.evidence.strip()) for finding in findings)
    return checked_case, checked


@dataclass(frozen=True)
class CriterionCompliance:
    """Exact compliance for one criterion; N/A leaves the denominator."""

    criterion: str
    met: int
    not_met: int
    not_applicable: int
    target: Fraction

    @property
    def applicable(self) -> int:
        return self.met + self.not_met

    @property
    def fraction(self) -> Fraction | None:
        return None if not self.applicable else Fraction(self.met, self.applicable)

    @property
    def meets_target(self) -> bool | None:
        return None if self.fraction is None else self.fraction >= self.target


@dataclass(frozen=True)
class CycleCompliance:
    """Whole-cycle compliance: pooled findings, not an average of rates.

    Pooling keeps a criterion judged on two cases from weighing as
    much as one judged on two hundred; per-criterion fractions stay
    beside the pooled figure so the weak criterion is still visible.
    """

    cycle_id: str
    topic_id: str
    cases: int
    target: Fraction
    criteria: tuple[CriterionCompliance, ...]

    @property
    def overall(self) -> Fraction | None:
        met = sum(item.met for item in self.criteria)
        applicable = sum(item.applicable for item in self.criteria)
        return None if not applicable else Fraction(met, applicable)

    @property
    def below_target(self) -> bool:
        return self.overall is not None and self.overall < self.target

    @property
    def weak_criteria(self) -> tuple[str, ...]:
        return tuple(item.criterion for item in self.criteria if item.meets_target is False)


def compliance(topic: AuditTopic, cycle: AuditCycle,
               findings: tuple[AuditFinding, ...], *, cases: int) -> CycleCompliance:
    """Count findings per criterion of ``topic`` into exact fractions."""
    counted = []
    for criterion in topic.criteria:
        outcomes = [item.outcome for item in findings if item.criterion == criterion]
        counted.append(CriterionCompliance(
            criterion, outcomes.count(CriterionOutcome.MET),
            outcomes.count(CriterionOutcome.NOT_MET),
            outcomes.count(CriterionOutcome.NOT_APPLICABLE), topic.target))
    return CycleCompliance(cycle.cycle_id, topic.topic_id, cases, topic.target, tuple(counted))


@dataclass(frozen=True)
class CriterionComparison:
    criterion: str
    current: Fraction | None
    previous: Fraction | None

    @property
    def delta(self) -> Fraction | None:
        if self.current is None or self.previous is None:
            return None
        return self.current - self.previous


@dataclass(frozen=True)
class CycleComparison:
    """Re-audit against its predecessor, criterion by criterion."""

    current: CycleCompliance
    previous: CycleCompliance
    criteria: tuple[CriterionComparison, ...]

    @property
    def overall_delta(self) -> Fraction | None:
        if self.current.overall is None or self.previous.overall is None:
            return None
        return self.current.overall - self.previous.overall

    @property
    def improved(self) -> tuple[str, ...]:
        return tuple(item.criterion for item in self.criteria
                     if item.delta is not None and item.delta > 0)

    @property
    def regressed(self) -> tuple[str, ...]:
        return tuple(item.criterion for item in self.criteria
                     if item.delta is not None and item.delta < 0)


def compare_cycles(current: CycleCompliance, previous: CycleCompliance) -> CycleComparison:
    """Compare two cycles of one topic; unlike topics do not compare."""
    if current.topic_id != previous.topic_id:
        reject("only cycles of the same audit topic compare", "audit_topics_differ")
    earlier = {item.criterion: item.fraction for item in previous.criteria}
    rows = tuple(CriterionComparison(item.criterion, item.fraction,
                                     earlier.get(item.criterion))
                 for item in current.criteria)
    return CycleComparison(current, previous, rows)


@dataclass(frozen=True)
class AuditActionPlan:
    """What will change after a cycle, optionally answered by CAPA.

    ``capa_id`` links the quality action that carries the work where
    one exists; the plan keeps its own owner and due date because the
    audit follow-up is chased at the next cycle even when CAPA closes
    on its own timetable.
    """

    action_id: str
    cycle_id: str
    description: str
    owner: str
    due_date: date
    criterion: str | None = None
    capa_id: str | None = None
    nonconformance_id: str | None = None
    status: CapaStatus = CapaStatus.PLANNED


def validate_action_plan(plan: AuditActionPlan, topic: AuditTopic) -> AuditActionPlan:
    """Normalise an action plan; its criterion must be the topic's."""
    if plan.criterion is not None and plan.criterion.strip() not in topic.criteria:
        reject(f"criterion {plan.criterion!r} is not judged by {topic.topic_id}",
               "unknown_audit_criterion")
    return replace(plan, action_id=validation.require_identifier(plan.action_id, "action_id"),
                   cycle_id=validation.require_identifier(plan.cycle_id, "cycle_id"),
                   description=validation.require_text(plan.description, "description"),
                   owner=validation.require_text(plan.owner, "owner"),
                   criterion=validation.require_optional_identifier(plan.criterion, "criterion"),
                   capa_id=validation.require_optional_identifier(plan.capa_id, "capa_id"),
                   nonconformance_id=validation.require_optional_identifier(
                       plan.nonconformance_id, "nonconformance_id"))
