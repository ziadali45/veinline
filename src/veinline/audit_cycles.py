"""Clinical audit compliance and cycle comparison.

Topic, cycle, case, and finding records live in
veinline.audit_cycle_records and are re-exported here. Compliance
is exact fractions; not-applicable leaves the denominator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline import validation
from veinline.audit_cycle_records import (
    CYCLE_TRANSITIONS,
    MAX_CRITERIA,
    MAX_TARGET_SAMPLE,
    AuditCase,
    AuditCycle,
    AuditFinding,
    AuditTopic,
    AuditTopicKind,
    CriterionOutcome,
    CycleStatus,
    SampleSource,
    validate_case,
    validate_cycle,
    validate_topic,
)
from veinline.failures import reject
from veinline.quality import CapaStatus

__all__ = [
    "CYCLE_TRANSITIONS",
    "MAX_CRITERIA",
    "MAX_TARGET_SAMPLE",
    "AuditActionPlan",
    "AuditCase",
    "AuditCycle",
    "AuditFinding",
    "AuditTopic",
    "AuditTopicKind",
    "CriterionComparison",
    "CriterionCompliance",
    "CriterionOutcome",
    "CycleComparison",
    "CycleCompliance",
    "CycleStatus",
    "SampleSource",
    "compare_cycles",
    "compliance",
    "validate_action_plan",
    "validate_case",
    "validate_cycle",
    "validate_topic",
]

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
    return validation.cleaned_record(plan, action_id=validation.require_identifier,
            cycle_id=validation.require_identifier, description=validation.require_text,
            owner=validation.require_text, criterion=validation.require_optional_identifier,
            capa_id=validation.require_optional_identifier,
            nonconformance_id=validation.require_optional_identifier)
