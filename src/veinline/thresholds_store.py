"""Persistence for transfusion threshold decisions.

A decision row freezes its inputs -- measurement, units, single-unit
reassessment, override reason and justification -- under a non-blank
actor with its audit row in the same transaction. Standing,
classification, dose bounds, and reassessment windows derive from
policy on every read, so history re-judges consistently if a
threshold ever changes; nothing verdict-shaped is stored.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction

from veinline import thresholds as th
from veinline.blood import ComponentType
from veinline.repository import Repository
from veinline.validation import exact_rate, validate_page


@dataclass(frozen=True)
class JudgedDecision:
    """One stored decision beside its derived assessment."""

    decision: th.ThresholdDecision
    assessment: th.ThresholdAssessment

    @property
    def inappropriate(self) -> bool:
        return self.assessment.inappropriate


@dataclass(frozen=True)
class ComponentThresholdCounts:
    component_type: ComponentType
    total: int
    inappropriate: int
    overrides: int


@dataclass(frozen=True)
class ThresholdSummary:
    """Aggregate appropriateness over the filtered decisions."""

    decisions: tuple[JudgedDecision, ...]  # one page, newest first
    total: int
    appropriate: int
    appropriate_with_override: int
    borderline: int
    inappropriate: int
    overrides: int
    multi_unit_decisions: int
    single_unit_breaches: int
    by_component: tuple[ComponentThresholdCounts, ...]

    @property
    def inappropriate_rate(self) -> Fraction | None:
        return exact_rate(self.inappropriate, self.total)

    @property
    def single_unit_compliance_rate(self) -> Fraction | None:
        """Compliant share of multi-unit decisions; None if there are none."""
        return exact_rate(self.multi_unit_decisions - self.single_unit_breaches,
                          self.multi_unit_decisions)


def _judged(decision: th.ThresholdDecision) -> JudgedDecision:
    return JudgedDecision(decision, th.assess_decision(decision))


class ThresholdStore(Repository):
    """Threshold decisions over a shared store."""

    def record_decision(self, decision: th.ThresholdDecision, *,
                        actor: str) -> JudgedDecision:
        """Record one decision, audited; the actor becomes recorded_by."""
        with self._write(actor) as recorder:
            stored = th.validate_decision(replace(decision, recorded_by=recorder))
            self._require_new("threshold_decisions", stored.decision_id,
                              "duplicate_threshold_decision")
            judged = _judged(stored)
            self._insert("threshold_decisions", stored)
            assessment = judged.assessment
            self._audit_event(
                recorder, "threshold_decision.record", stored.decision_id,
                f"{stored.patient_ref} {stored.component_type.value} "
                f"{stored.context.value} {stored.policy.measurement} "
                f"{assessment.measurement} {stored.policy.unit_label}, "
                f"{stored.units_given} unit(s), {assessment.standing.value}, "
                f"{assessment.classification.value}"
                + (f", override {stored.override_reason.value}: "
                   f"{stored.override_justification}"
                   if stored.override_reason is not th.OverrideReason.NONE else ""))
        return judged

    def get_decision(self, decision_id: str) -> JudgedDecision:
        decision = self._get("threshold_decisions", decision_id.strip(),
                             "threshold_decision_not_found", th.ThresholdDecision)
        return _judged(decision)

    def _matching(self, patient_ref: str | None,
                  component_type: ComponentType | None) -> tuple[JudgedDecision, ...]:
        conditions, bound = [], []
        if patient_ref is not None:
            conditions.append("patient_ref = ?")
            bound.append(patient_ref.strip())
        if component_type is not None:
            conditions.append("component_type = ?")
            bound.append(component_type.value)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = self._query_records(
            th.ThresholdDecision,
            f"SELECT * FROM threshold_decisions{where} "
            "ORDER BY decided_at DESC, decision_id DESC", tuple(bound))
        return tuple(_judged(decision) for decision in rows)

    def summary(self, *, patient_ref: str | None = None,
                component_type: ComponentType | None = None,
                classification: th.Appropriateness | None = None,
                limit: int = 100, offset: int = 0) -> ThresholdSummary:
        """Counts over every matching decision; the page is newest first."""
        validate_page(limit, offset)
        judged = [item for item in self._matching(patient_ref, component_type)
                  if classification is None
                  or item.assessment.classification is classification]

        def count(verdict: th.Appropriateness) -> int:
            return sum(1 for item in judged if item.assessment.classification is verdict)

        multi = [item for item in judged if item.decision.units_given > 1]
        by_component = tuple(
            ComponentThresholdCounts(
                component,
                sum(1 for item in judged if item.decision.component_type is component),
                sum(1 for item in judged if item.decision.component_type is component
                    and item.inappropriate),
                sum(1 for item in judged if item.decision.component_type is component
                    and item.decision.override_reason is not th.OverrideReason.NONE))
            for component in (ComponentType.RED_CELLS, ComponentType.PLATELETS,
                              ComponentType.PLASMA, ComponentType.CRYOPRECIPITATE)
            if any(item.decision.component_type is component for item in judged))
        return ThresholdSummary(
            tuple(judged[offset:offset + limit]), len(judged),
            count(th.Appropriateness.APPROPRIATE),
            count(th.Appropriateness.APPROPRIATE_WITH_OVERRIDE),
            count(th.Appropriateness.BORDERLINE),
            count(th.Appropriateness.INAPPROPRIATE),
            sum(1 for item in judged
                if item.decision.override_reason is not th.OverrideReason.NONE),
            len(multi),
            sum(1 for item in multi if not item.assessment.single_unit_compliant),
            by_component)
