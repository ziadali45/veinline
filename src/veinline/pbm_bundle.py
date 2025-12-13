"""All-or-none PBM bundle compliance scoring.

The bundle is scored from a screening and whatever plan, salvage,
and transfusion episodes were recorded against it: only applicable
elements enter the denominator, so tranexamic acid withheld for a
genuine contraindication and salvage for a procedure that cannot
use it are neither credited nor penalised. The records and policy
assessments it reads live in ``veinline.pbm``; this module is the
scoring seam over them.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.pbm import (
    CellSalvageRecord,
    IronAction,
    PbmPlan,
    PreopScreening,
    TransfusionEpisode,
    TxaDecision,
    assess_txa,
    evaluate_episode,
)

# Screening inside this window leaves no time to optimise, so the
# bundle counts it as late even when every later element is done.
SCREENING_TIMELY_DAYS = 14


@dataclass(frozen=True)
class BundleElement:
    name: str
    applicable: bool
    satisfied: bool
    reason_code: str


@dataclass(frozen=True)
class BundleCompliance:
    """All-or-none bundle score for one screening, exact throughout.

    Only applicable elements enter the denominator: tranexamic acid
    withheld for a genuine contraindication and salvage for a
    procedure that cannot use it are neither credited nor penalised,
    so the score cannot be inflated by easy elements or sunk by
    impossible ones. Compliant means every applicable element.
    """

    screening_id: str
    elements: tuple[BundleElement, ...]
    score: Fraction

    @property
    def applicable_count(self) -> int:
        return sum(1 for element in self.elements if element.applicable)

    @property
    def satisfied_count(self) -> int:
        return sum(1 for element in self.elements if element.applicable and element.satisfied)

    @property
    def compliant(self) -> bool:
        return self.score == 1

    @property
    def missed(self) -> tuple[str, ...]:
        return tuple(element.name for element in self.elements
                     if element.applicable and not element.satisfied)


def _screening_element(screening: PreopScreening) -> BundleElement:
    days = screening.days_to_surgery
    if days is None:
        return BundleElement("screening_timely", True, True, "surgery_date_not_set")
    timely = days >= SCREENING_TIMELY_DAYS
    reason = "screened_at_least_14_days_before_surgery" if timely else "screened_late"
    return BundleElement("screening_timely", True, timely, reason)


def _iron_element(screening: PreopScreening, plan: PbmPlan | None) -> BundleElement:
    if not screening.optimisation_needed:
        return BundleElement("iron_therapy", False, False, "optimisation_not_needed")
    acted = plan is not None and plan.iron_action in (
        IronAction.ORAL, IronAction.INTRAVENOUS, IronAction.REFERRAL)
    reason = "iron_plan_recorded" if acted else "iron_plan_missing"
    return BundleElement("iron_therapy", True, acted, reason)


def _txa_element(screening: PreopScreening, plan: PbmPlan | None) -> BundleElement:
    if not screening.procedure.txa_indicated:
        return BundleElement("tranexamic_acid", False, False, "txa_not_indicated")
    contraindicated = plan is not None and assess_txa(
        screening, plan.txa_contraindications).absolute_contraindications
    if contraindicated:
        return BundleElement("tranexamic_acid", False, False, "txa_contraindicated_withheld")
    given = plan is not None and plan.txa_decision is TxaDecision.GIVE
    return BundleElement("tranexamic_acid", True, given,
                         "txa_given" if given else "txa_not_given")


def _salvage_element(screening: PreopScreening,
                     salvage: tuple[CellSalvageRecord, ...]) -> BundleElement:
    if not screening.procedure.salvage_eligible:
        return BundleElement("cell_salvage", False, False, "salvage_not_eligible")
    returned = any(record.returned_ml > 0 for record in salvage)
    return BundleElement("cell_salvage", True, returned,
                         "salvage_returned" if returned else "salvage_not_returned")


def _episode_elements(screening: PreopScreening,
                      episodes: tuple[TransfusionEpisode, ...]) -> tuple[BundleElement, ...]:
    evaluations = [evaluate_episode(episode, screening.procedure) for episode in episodes]
    threshold_ok = bool(evaluations) and all(item.threshold_compliant for item in evaluations)
    single_ok = bool(evaluations) and all(item.single_unit_compliant for item in evaluations)
    return (
        BundleElement("restrictive_threshold", bool(episodes), threshold_ok,
                      "threshold_respected" if threshold_ok else "threshold_breached"),
        BundleElement("single_unit", bool(episodes), single_ok,
                      "single_unit_respected" if single_ok else "single_unit_breached"),
    )


def evaluate_bundle(screening: PreopScreening, plan: PbmPlan | None,
                    salvage: tuple[CellSalvageRecord, ...],
                    episodes: tuple[TransfusionEpisode, ...]) -> BundleCompliance:
    elements = (_screening_element(screening), _iron_element(screening, plan),
                _txa_element(screening, plan), _salvage_element(screening, salvage),
                *_episode_elements(screening, episodes))
    applicable = [element for element in elements if element.applicable]
    satisfied = sum(1 for element in applicable if element.satisfied)
    # Screening is always applicable, so the denominator is never zero.
    score = Fraction(satisfied, len(applicable))
    return BundleCompliance(screening.screening_id, elements, score)
