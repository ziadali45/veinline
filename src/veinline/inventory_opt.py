"""Inventory optimisation: par levels, age profile, policy simulation.

Demand is whole issued units per day for one component/group cell.
Every mean, variance, and rate is an exact Fraction; the only
rounding is the ceiling to whole shelf units. Safety stock never
passes through a float square root (see ``ceil_sqrt``). Beside
forecasting (what demand will be), this answers how much to hold,
when to reorder, how fresh the shelf is, and what a policy would
have done against the demand that actually happened.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, isqrt

from veinline.blood import BloodGroup, ComponentType, compatible_donor_groups
from veinline.failures import reject
from veinline.forecasting import (
    MAX_HORIZON_DAYS,
    MAX_SERIES_DAYS,
    checked_daily,
    checked_units,
    days_of_cover,
)
from veinline.validation import ParseableEnum, require_int_range

MAX_LEAD_DAYS = MAX_REVIEW_DAYS = 90

# One-sided normal service levels and their z values, exact to the
# four decimals inventory practice tabulates. A level outside the
# table is refused, never interpolated: a planner who asks for 96%
# must choose the 95% or 97.5% policy they actually mean.
SERVICE_LEVEL_Z: dict[Fraction, Fraction] = {
    Fraction(80, 100): Fraction(8416, 10000), Fraction(85, 100): Fraction(10364, 10000),
    Fraction(90, 100): Fraction(12816, 10000), Fraction(95, 100): Fraction(16449, 10000),
    Fraction(975, 1000): Fraction(196, 100), Fraction(99, 100): Fraction(23263, 10000),
    Fraction(995, 1000): Fraction(25758, 10000), Fraction(999, 1000): Fraction(30902, 10000),
}


def service_level_z(service_level: Fraction) -> Fraction:
    """Exact tabulated z for ``service_level``; unknown levels refuse."""
    if not isinstance(service_level, Fraction) or service_level not in SERVICE_LEVEL_Z:
        known = ", ".join(str(level) for level in sorted(SERVICE_LEVEL_Z))
        reject(f"service level {service_level} is not tabulated; choose one of {known}",
               "unknown_service_level")
    return SERVICE_LEVEL_Z[service_level]


def checked_demand(demand: Sequence[int]) -> tuple[int, ...]:
    """Validate a daily demand history: non-empty whole units."""
    if not demand:
        reject("demand history must not be empty", "empty_demand_history")
    if len(demand) > MAX_SERIES_DAYS:
        reject(f"demand history exceeds {MAX_SERIES_DAYS} days", "demand_history_too_long")
    return tuple(checked_units(units, "demand_units") for units in demand)


def _days(value: int, field: str, *, minimum: int, maximum: int) -> int:
    return require_int_range(value, field, minimum=minimum, maximum=maximum)


@dataclass(frozen=True)
class DemandStats:
    """Exact mean and population variance (divide by n, not n-1:
    the history is the whole window tuned against, so one day has
    variance zero rather than an undefined sample variance)."""

    days: int
    total_units: int
    mean_daily: Fraction
    variance_daily: Fraction
    peak_daily: int


def demand_stats(demand: Sequence[int]) -> DemandStats:
    """Exact statistics of ``demand``; variance by E[x^2] - mean^2."""
    series = checked_demand(demand)
    mean = Fraction(sum(series), len(series))
    mean_square = Fraction(sum(units * units for units in series), len(series))
    return DemandStats(len(series), sum(series), mean, mean_square - mean * mean,
                       max(series))


def ceil_sqrt(value: Fraction) -> int:
    """Smallest whole number whose square is at least ``value``,
    by integer root plus exact correction; no float in the chain."""
    if not isinstance(value, Fraction) or value < 0:
        reject("square root needs a non-negative fraction", "bad_sqrt_value")
    root = isqrt(value.numerator // value.denominator)
    while Fraction(root * root) < value:
        root += 1
    while root > 0 and Fraction((root - 1) * (root - 1)) >= value:
        root -= 1
    return root


def safety_stock(variance_daily: Fraction, interval_days: int,
                 service_level: Fraction) -> int:
    """Whole safety units over an interval: daily demands treated
    as independent, so interval variance scales with its length and
    safety stock is the exact ceiling of ``z * sqrt(that)``."""
    if not isinstance(variance_daily, Fraction) or variance_daily < 0:
        reject("daily variance must be a non-negative fraction", "bad_variance")
    interval = _days(interval_days, "interval_days", minimum=0, maximum=MAX_HORIZON_DAYS)
    return _safety(variance_daily, interval, service_level_z(service_level))


def _safety(variance_daily: Fraction, interval: int, z: Fraction) -> int:
    return ceil_sqrt(z * z * variance_daily * interval)


@dataclass(frozen=True)
class ParLevel:
    """Periodic-review policy for one cell. ``reorder_point`` covers
    lead-time mean plus lead safety; ``order_up_to`` (the par level)
    covers mean and safety over lead + review, because stock ordered
    at a review must last until the next order arrives."""

    stats: DemandStats
    lead_days: int
    review_days: int
    service_level: Fraction
    z: Fraction
    lead_safety_stock: int
    reorder_point: int
    protection_safety_stock: int
    order_up_to: int

    @property
    def par_level(self) -> int:
        return self.order_up_to

    @property
    def lead_mean(self) -> Fraction:
        return self.stats.mean_daily * self.lead_days

    @property
    def lead_variance(self) -> Fraction:
        return self.stats.variance_daily * self.lead_days

    @property
    def protection_mean(self) -> Fraction:
        return self.stats.mean_daily * (self.lead_days + self.review_days)

    @property
    def protection_variance(self) -> Fraction:
        return self.stats.variance_daily * (self.lead_days + self.review_days)


def par_level(demand: Sequence[int], *, lead_days: int, review_days: int,
              service_level: Fraction) -> ParLevel:
    """Derive reorder point and order-up-to par from demand history."""
    stats = demand_stats(demand)
    lead = _days(lead_days, "lead_days", minimum=0, maximum=MAX_LEAD_DAYS)
    review = _days(review_days, "review_days", minimum=1, maximum=MAX_REVIEW_DAYS)
    z = service_level_z(service_level)
    lead_safety = _safety(stats.variance_daily, lead, z)
    protection = lead + review
    protection_safety = _safety(stats.variance_daily, protection, z)
    return ParLevel(
        stats=stats, lead_days=lead, review_days=review,
        service_level=service_level, z=z, lead_safety_stock=lead_safety,
        reorder_point=ceil(stats.mean_daily * lead) + lead_safety,
        protection_safety_stock=protection_safety,
        order_up_to=ceil(stats.mean_daily * protection) + protection_safety)


@dataclass(frozen=True)
class StockAssessment:
    """Shelf stock judged against a par policy."""

    available: int
    par_level: int
    reorder_point: int

    @property
    def below_par(self) -> bool:
        return self.available < self.par_level

    @property
    def at_or_below_reorder(self) -> bool:
        return self.available <= self.reorder_point

    @property
    def shortfall_units(self) -> int:
        return max(0, self.par_level - self.available)

    @property
    def surplus_units(self) -> int:
        return max(0, self.available - self.par_level)


def assess_stock(available: int, policy: ParLevel) -> StockAssessment:
    """Judge ``available`` against ``policy``; below par is strict."""
    shelf = checked_units(available, "available")
    return StockAssessment(shelf, policy.par_level, policy.reorder_point)


class AgeBucket(ParseableEnum):
    """Shelf-life fraction elapsed; lower bounds inclusive."""

    FRESH = "fresh"  # under a quarter of shelf life gone
    MID = "mid"  # a quarter to a half
    AGEING = "ageing"  # a half to three quarters
    OLD = "old"  # three quarters to expiry
    EXPIRED = "expired"  # at or past expiry, still on the shelf


@dataclass(frozen=True)
class AgedUnit:
    """One shelf unit's whole days of age against its shelf life."""

    age_days: int
    shelf_life_days: int

    @property
    def remaining_days(self) -> int:
        return self.shelf_life_days - self.age_days

    @property
    def freshness(self) -> Fraction:
        """Remaining shelf-life share, floored at zero once expired."""
        return Fraction(max(0, self.remaining_days), self.shelf_life_days)


def checked_aged(unit: AgedUnit) -> AgedUnit:
    checked_units(unit.age_days, "age_days")
    _days(unit.shelf_life_days, "shelf_life_days", minimum=1, maximum=MAX_SERIES_DAYS)
    return unit


def age_bucket(unit: AgedUnit) -> AgeBucket:
    """Exact bucket by elapsed shelf-life fraction; bounds inclusive."""
    checked_aged(unit)
    elapsed = Fraction(unit.age_days, unit.shelf_life_days)
    for bound, bucket in ((Fraction(1), AgeBucket.EXPIRED),
                          (Fraction(3, 4), AgeBucket.OLD),
                          (Fraction(1, 2), AgeBucket.AGEING),
                          (Fraction(1, 4), AgeBucket.MID)):
        if elapsed >= bound:
            return bucket
    return AgeBucket.FRESH


_BUCKET_ORDER = {bucket: index for index, bucket in enumerate(AgeBucket)}


@dataclass(frozen=True)
class AgeProfile:
    """Exact age distribution and freshness of one shelf cell."""

    counts: tuple[int, ...]  # per AgeBucket, in declaration order
    mean_age_days: Fraction | None
    mean_remaining_days: Fraction | None
    freshness_index: Fraction | None  # mean remaining-life share
    oldest_age_days: int | None

    @property
    def total_units(self) -> int:
        return sum(self.counts)

    def count(self, bucket: AgeBucket) -> int:
        return self.counts[_BUCKET_ORDER[bucket]]

    @property
    def fresh(self) -> int:
        return self.count(AgeBucket.FRESH)

    @property
    def mid(self) -> int:
        return self.count(AgeBucket.MID)

    @property
    def ageing(self) -> int:
        return self.count(AgeBucket.AGEING)

    @property
    def old(self) -> int:
        return self.count(AgeBucket.OLD)

    @property
    def expired(self) -> int:
        return self.count(AgeBucket.EXPIRED)

    def share(self, bucket: AgeBucket) -> Fraction | None:
        """Exact bucket share; ``None`` on an empty shelf."""
        return None if not self.total_units else Fraction(self.count(bucket),
                                                           self.total_units)


def age_profile(units: Sequence[AgedUnit]) -> AgeProfile:
    """Bucket ``units`` exactly; an empty shelf profiles as zeros."""
    checked = [checked_aged(unit) for unit in units]
    counts = dict.fromkeys(AgeBucket, 0)
    for unit in checked:
        counts[age_bucket(unit)] += 1
    total = len(checked)
    if not total:
        return AgeProfile((0, 0, 0, 0, 0), None, None, None, None)
    return AgeProfile(
        counts=tuple(counts[bucket] for bucket in AgeBucket),
        mean_age_days=Fraction(sum(u.age_days for u in checked), total),
        mean_remaining_days=Fraction(sum(u.remaining_days for u in checked), total),
        freshness_index=sum((u.freshness for u in checked), Fraction(0)) / total,
        oldest_age_days=max(u.age_days for u in checked))


@dataclass(frozen=True)
class SubstitutionCover:
    """Cover for one recipient group counting compatible substitutes.

    Exact-group cover understates what the shelf can actually do;
    total usable cover overstates safety if it silently spends the
    universal stock. Both are stated, with the substitution share
    between them, so the trade-off stays visible and exact.
    """

    component_type: ComponentType
    blood_group: BloodGroup
    exact_units: int
    substitute_units: int
    incompatible_units: int
    substitute_groups: tuple[BloodGroup, ...]
    exact_cover_days: Fraction | None
    total_cover_days: Fraction | None
    substitution_share: Fraction | None
    shortfall_after_substitution: int | None

    @property
    def total_usable_units(self) -> int:
        return self.exact_units + self.substitute_units

    @property
    def cover_gain_days(self) -> Fraction | None:
        if self.exact_cover_days is None or self.total_cover_days is None:
            return None
        return self.total_cover_days - self.exact_cover_days


def substitution_cover(available_by_group: Mapping[BloodGroup, int],
                       component_type: ComponentType, blood_group: BloodGroup,
                       daily: Fraction, *, par_units: int | None = None
                       ) -> SubstitutionCover:
    """Exact/substitute/incompatible split of shelf stock for a group."""
    checked_daily(daily)
    shelf = {group: checked_units(units, "available")
             for group, units in available_by_group.items()}
    substitutes = tuple(group for group in compatible_donor_groups(blood_group,
                                                                   component_type)
                        if group is not blood_group)
    exact = shelf.get(blood_group, 0)
    substitute = sum(shelf.get(group, 0) for group in substitutes)
    incompatible = sum(shelf.values()) - exact - substitute
    usable = exact + substitute
    shortfall = None
    if par_units is not None:
        shortfall = max(0, checked_units(par_units, "par_units") - usable)
    return SubstitutionCover(
        component_type=component_type, blood_group=blood_group, exact_units=exact,
        substitute_units=substitute, incompatible_units=incompatible,
        substitute_groups=substitutes,
        exact_cover_days=days_of_cover(exact, daily),
        total_cover_days=days_of_cover(usable, daily),
        substitution_share=None if not usable else Fraction(substitute, usable),
        shortfall_after_substitution=shortfall)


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
    lead = _days(lead_days, "lead_days", minimum=1, maximum=MAX_LEAD_DAYS)
    review_period = _days(review_days, "review_days", minimum=1,
                          maximum=MAX_REVIEW_DAYS)
    shelf_life = _days(shelf_life_days, "shelf_life_days", minimum=1,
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


@dataclass(frozen=True)
class CandidateResult:
    """A candidate with its replayed outcome and exact rank keys."""

    candidate: PolicyCandidate
    run: PolicySimulation

    @property
    def fill_rate(self) -> Fraction:
        """Fill rate for ranking; zero demand ranks every policy full."""
        return self.run.fill_rate if self.run.fill_rate is not None else Fraction(1)

    @property
    def wastage_rate(self) -> Fraction:
        rate = self.run.wastage_rate
        return rate if rate is not None else Fraction(0)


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

