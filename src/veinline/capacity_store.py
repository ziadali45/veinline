"""Persistence for donor centre capacity plans and scenarios.

A plan row freezes the inputs exactly as recorded (yield as exact
fraction text); every throughput, gap, and ratio is derived live by
``veinline.capacity.assess``, so a stored plan can never disagree
with the arithmetic that judges it. Scenarios store deltas only and
are judged against their plan on read. Every write carries actor and
audit in one transaction; plans and scenarios are immutable once
recorded -- a changed centre is a new plan.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.capacity import (
    CapacityAssessment,
    CapacityInputs,
    CapacityPlan,
    ScenarioAssessment,
    ScenarioRecord,
    assess,
    assess_scenario,
    validate_plan,
    validate_scenario,
)
from veinline.repository import Repository
from veinline.validation import validate_page


@dataclass(frozen=True)
class PlanAssessment:
    """A stored plan beside its derived assessment."""

    plan: CapacityPlan
    assessment: CapacityAssessment


@dataclass(frozen=True)
class RecordedScenario:
    """A stored scenario beside its judgement against the plan."""

    scenario: ScenarioRecord
    result: ScenarioAssessment


@dataclass(frozen=True)
class CapacitySummary:
    """Aggregate standing across recorded plans."""

    plans: tuple[PlanAssessment, ...]
    total_demand: int
    total_effective: int
    total_shortfall: int  # sum of positive gaps only
    shortfall_plans: int
    expected_usable: Fraction
    worst_coverage_plan: str | None  # lowest coverage; ties by plan_id

    @property
    def shortfall(self) -> bool:
        return self.shortfall_plans > 0


class CapacityStore(Repository):
    """Capacity plans and scenarios over a shared store."""

    def record_plan(self, plan_id: str, centre_name: str, inputs: CapacityInputs,
                    *, at: datetime, notes: str = "", actor: str) -> PlanAssessment:
        """Record one centre plan, audited; duplicate ids refused."""
        with self._write(actor, at) as recorder:
            self._require_new("capacity_plans", plan_id.strip(), "duplicate_plan")
            plan = validate_plan(CapacityPlan(
                plan_id=plan_id, centre_name=centre_name, inputs=inputs,
                recorded_at=at, actor=recorder, notes=notes))
            self._insert("capacity_plans", plan)
            result = assess(plan.inputs)
            detail = (f"{plan.centre_name} effective {result.effective_capacity}"
                      f" demand {inputs.demand_donations} gap {result.demand_gap}"
                      f" bottleneck {result.bottleneck}")
            self._audit_event(recorder, "capacity.plan", plan.plan_id, detail)
        return PlanAssessment(plan, result)

    def get_plan(self, plan_id: str) -> CapacityPlan:
        return self._get("capacity_plans", plan_id, "plan_not_found", CapacityPlan)

    def assess_plan(self, plan_id: str) -> PlanAssessment:
        plan = self.get_plan(plan_id)
        return PlanAssessment(plan, assess(plan.inputs))

    def list_plans(self, *, centre_name: str | None = None, limit: int = 100,
                   offset: int = 0) -> tuple[PlanAssessment, ...]:
        plans = self._page("capacity_plans", {"centre_name": centre_name},
                           "recorded_at, plan_id", CapacityPlan,
                           limit=limit, offset=offset)
        return tuple(PlanAssessment(plan, assess(plan.inputs)) for plan in plans)

    def record_scenario(self, scenario: ScenarioRecord, *, at: datetime,
                        actor: str) -> RecordedScenario:
        """Record one scenario delta against its plan, audited.

        The variant is judged before the write, so a scenario whose
        deltas leave the runnable bounds (an over-long session, say)
        is refused and nothing is stored.
        """
        with self._write(actor, at) as recorder:
            checked = validate_scenario(
                replace(scenario, recorded_at=at, actor=recorder))
            self._require_new("capacity_scenarios", checked.scenario_id,
                              "duplicate_scenario")
            plan = self.get_plan(checked.plan_id)
            result = assess_scenario(plan, checked)
            self._insert("capacity_scenarios", checked)
            detail = (f"plan {checked.plan_id} gain {result.capacity_gain}"
                      f" usable {result.usable_gain}"
                      f" closes_gap {result.closes_gap}")
            self._audit_event(recorder, "capacity.scenario",
                              checked.scenario_id, detail)
        return RecordedScenario(checked, result)

    def list_scenarios(self, plan_id: str, *, limit: int = 100,
                       offset: int = 0) -> tuple[RecordedScenario, ...]:
        plan = self.get_plan(plan_id)
        scenarios = self._page("capacity_scenarios", {"plan_id": plan_id},
                               "recorded_at, scenario_id", ScenarioRecord,
                               limit=limit, offset=offset)
        return tuple(RecordedScenario(scenario, assess_scenario(plan, scenario))
                     for scenario in scenarios)

    def summary(self, *, centre_name: str | None = None, limit: int = 100,
                offset: int = 0) -> CapacitySummary:
        """Aggregate the listed plans; paging bounds the aggregate."""
        validate_page(limit, offset)
        plans = self.list_plans(centre_name=centre_name, limit=limit, offset=offset)
        coverages = [(item.assessment.coverage, item.plan.plan_id) for item in plans
                     if item.assessment.coverage is not None]
        worst = min(coverages)[1] if coverages else None
        return CapacitySummary(
            plans=plans,
            total_demand=sum(item.plan.inputs.demand_donations for item in plans),
            total_effective=sum(item.assessment.effective_capacity for item in plans),
            total_shortfall=sum(max(item.assessment.demand_gap, 0) for item in plans),
            shortfall_plans=sum(1 for item in plans if item.assessment.shortfall),
            expected_usable=sum((item.assessment.expected_usable for item in plans),
                                Fraction(0)),
            worst_coverage_plan=worst)
