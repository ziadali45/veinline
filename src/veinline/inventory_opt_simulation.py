"""Policy simulation: replaying demand under a reorder policy.

Nothing is randomised: the same history and policy always replay
identically, FEFO, with exact Fraction rates. Candidate policies
are ranked lexicographically -- fill rate, then wastage, then
unmet units, then the cheaper par -- never by a blended score
hiding the trade-off. Par-level derivation lives in
``veinline.inventory_opt_policy``; both are re-exported from
``veinline.inventory_opt``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.forecasting import MAX_SERIES_DAYS, checked_units
from veinline.inventory_opt_policy import (
    MAX_LEAD_DAYS,
    MAX_REVIEW_DAYS,
    checked_days,
    checked_demand,
)


@dataclass(frozen=True)
class SimulationDay:
    """One simulated day: arrivals, expiry, demand, order, close."""

    day: int  # 1-based position in the demand history
    arrived_units: int
    wasted_units: int
    demand_units: int
    fulfilled_units: int
    unmet_units: int
    ordered_units: int
    closing_units: int


@dataclass(frozen=True)
class PolicySimulation:
    """What a reorder/order-up-to policy would have done, exactly.

    Rates are Fractions: fill rate over total demand (``None`` at
    zero demand), wastage over resolved units (fulfilled + wasted,
    ``None`` when none resolved), stockout share over days, and
    mean closing stock over the whole horizon.
    """

    days: int
    opening_units: int
    reorder_point: int
    order_up_to: int
    lead_days: int
    review_days: int
    shelf_life_days: int
    trace: tuple[SimulationDay, ...]

    @property
    def total_demand(self) -> int:
        return sum(day.demand_units for day in self.trace)

    @property
    def fulfilled_units(self) -> int:
        return sum(day.fulfilled_units for day in self.trace)

    @property
    def unmet_units(self) -> int:
        return sum(day.unmet_units for day in self.trace)

    @property
    def stockout_days(self) -> int:
        return sum(1 for day in self.trace if day.unmet_units)

    @property
    def wastage_units(self) -> int:
        return sum(day.wasted_units for day in self.trace)

    @property
    def orders_placed(self) -> int:
        return sum(1 for day in self.trace if day.ordered_units)

    @property
    def units_ordered(self) -> int:
        return sum(day.ordered_units for day in self.trace)

    @property
    def closing_units(self) -> int:
        return self.trace[-1].closing_units

    @property
    def fill_rate(self) -> Fraction | None:
        if not self.total_demand:
            return None
        return Fraction(self.fulfilled_units, self.total_demand)

    @property
    def wastage_rate(self) -> Fraction | None:
        resolved = self.fulfilled_units + self.wastage_units
        return None if not resolved else Fraction(self.wastage_units, resolved)

    @property
    def stockout_rate(self) -> Fraction:
        return Fraction(self.stockout_days, self.days)

    @property
    def average_closing_units(self) -> Fraction:
        return Fraction(sum(day.closing_units for day in self.trace), self.days)

    @property
    def had_stockout(self) -> bool:
        return self.unmet_units > 0


def simulate_policy(demand: Sequence[int], *, opening_units: int,
                    reorder_point: int, order_up_to: int, lead_days: int,
                    shelf_life_days: int, review_days: int = 1,
                    opening_age_days: int = 0) -> PolicySimulation:
    """Replay ``demand`` under a periodic-review policy, FEFO.

    Each day in order: orders due arrive fresh; batches reaching
    their shelf life expire as wastage (a batch arriving on day d
    serves d .. d+shelf-1); demand is fulfilled oldest-expiry
    first, the rest unmet; then, on a review day (every
    ``review_days``-th day), if inventory position -- shelf plus
    pipeline -- is at or below the reorder point, order up to par,
    arriving ``lead_days`` later. Opening stock is one batch aged
    ``opening_age_days``. Nothing is randomised: the same history
    and policy always replay identically.
    """
    history = checked_demand(demand)
    opening = checked_units(opening_units, "opening_units")
    reorder = checked_units(reorder_point, "reorder_point")
    par = checked_units(order_up_to, "order_up_to")
    if par < reorder:
        reject("order_up_to must not be below reorder_point", "par_below_reorder")
    lead = checked_days(lead_days, "lead_days", minimum=1, maximum=MAX_LEAD_DAYS)
    review_period = checked_days(review_days, "review_days", minimum=1,
                          maximum=MAX_REVIEW_DAYS)
    shelf_life = checked_days(shelf_life_days, "shelf_life_days", minimum=1,
                       maximum=MAX_SERIES_DAYS)
    opening_age = checked_units(opening_age_days, "opening_age_days")
    # Batches as [units, expiry day index]; pipeline by arrival day.
    batches: list[list[int]] = [[opening, shelf_life - opening_age]] if opening else []
    pipeline: dict[int, int] = {}
    trace: list[SimulationDay] = []
    for index, wanted in enumerate(history):
        arrived = pipeline.pop(index, 0)
        if arrived:
            batches.append([arrived, index + shelf_life])
        wasted = sum(qty for qty, expiry in batches if expiry <= index)
        batches = [batch for batch in batches if batch[1] > index]
        batches.sort(key=lambda batch: batch[1])
        remaining = wanted
        for batch in batches:
            taken = min(batch[0], remaining)
            batch[0] -= taken
            remaining -= taken
        batches = [batch for batch in batches if batch[0] > 0]
        closing = sum(batch[0] for batch in batches)
        ordered = 0
        if (index + 1) % review_period == 0:
            position = closing + sum(pipeline.values())
            if position <= reorder and par > position:
                ordered = par - position
                pipeline[index + lead] = pipeline.get(index + lead, 0) + ordered
        trace.append(SimulationDay(index + 1, arrived, wasted, wanted,
                                   wanted - remaining, remaining, ordered, closing))
    return PolicySimulation(
        days=len(history), opening_units=opening, reorder_point=reorder,
        order_up_to=par, lead_days=lead, review_days=review_period,
        shelf_life_days=shelf_life, trace=tuple(trace))



@dataclass(frozen=True)
class PolicyCandidate:
    """One reorder/order-up-to pair offered for comparison."""

    reorder_point: int
    order_up_to: int


def _rate_or(rate: Fraction | None, fallback: Fraction) -> Fraction:
    """A possibly-undefined rate with its ranking fallback."""
    return rate if rate is not None else fallback


@dataclass(frozen=True)
class CandidateResult:
    """A candidate with its replayed outcome and exact rank keys."""

    candidate: PolicyCandidate
    run: PolicySimulation

    @property
    def fill_rate(self) -> Fraction:
        """Fill rate for ranking; zero demand ranks every policy full."""
        return _rate_or(self.run.fill_rate, Fraction(1))

    @property
    def wastage_rate(self) -> Fraction:
        return _rate_or(self.run.wastage_rate, Fraction(0))


def rank_candidates(demand: Sequence[int],
                    candidates: Sequence[PolicyCandidate], *,
                    opening_units: int, lead_days: int,
                    shelf_life_days: int, review_days: int = 1
                    ) -> tuple[CandidateResult, ...]:
    """Replay every candidate over ``demand`` and rank them exactly.

    Ranking is lexicographic and stated, never a blended score
    hiding the trade-off: highest fill rate first, then lowest
    wastage rate, then fewest unmet units, then the smaller par
    level (the cheaper shelf that achieves the same outcome).
    Duplicate candidates are refused: comparing a policy with
    itself proves nothing.
    """
    if not candidates:
        reject("at least one policy candidate is required", "no_candidates")
    pairs = [(candidate.reorder_point, candidate.order_up_to)
             for candidate in candidates]
    if len(set(pairs)) != len(pairs):
        reject("policy candidates must be distinct", "duplicate_candidate")
    results = [CandidateResult(candidate, simulate_policy(
        demand, opening_units=opening_units,
        reorder_point=candidate.reorder_point,
        order_up_to=candidate.order_up_to, lead_days=lead_days,
        shelf_life_days=shelf_life_days, review_days=review_days))
        for candidate in candidates]
    return tuple(sorted(results, key=lambda result: (
        -result.fill_rate, result.wastage_rate, result.run.unmet_units,
        result.candidate.order_up_to, result.candidate.reorder_point)))
