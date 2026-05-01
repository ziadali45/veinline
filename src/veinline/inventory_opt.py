"""Inventory optimisation: shelf age, substitution, policy replay.

Beside forecasting (what demand will be), this answers how much to
hold, when to reorder, how fresh the shelf is, and what a policy
would have done against the demand that actually happened. The
par-level arithmetic (service levels, demand statistics, safety
stock, reorder point and order-up-to) lives in
``veinline.inventory_opt_policy``, the demand replay and
candidate ranking in ``veinline.inventory_opt_simulation``, and
both are re-exported here so existing callers keep working; this
module keeps the age profile and substitution cover of the shelf
as found.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType, compatible_donor_groups
from veinline.forecasting import MAX_SERIES_DAYS, checked_daily, checked_units, days_of_cover
from veinline.inventory_opt_policy import (
    MAX_LEAD_DAYS,
    MAX_REVIEW_DAYS,
    SERVICE_LEVEL_Z,
    DemandStats,
    ParLevel,
    StockAssessment,
    assess_stock,
    ceil_sqrt,
    checked_days,
    checked_demand,
    demand_stats,
    par_level,
    safety_stock,
    service_level_z,
)
from veinline.inventory_opt_simulation import (
    CandidateResult,
    PolicyCandidate,
    PolicySimulation,
    SimulationDay,
    rank_candidates,
    simulate_policy,
)
from veinline.validation import ParseableEnum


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
    checked_days(unit.shelf_life_days, "shelf_life_days", minimum=1, maximum=MAX_SERIES_DAYS)
    return unit


# Lower elapsed-fraction bounds, highest first; bounds inclusive.
_BUCKET_BOUNDS = ((Fraction(1), AgeBucket.EXPIRED), (Fraction(3, 4), AgeBucket.OLD),
                  (Fraction(1, 2), AgeBucket.AGEING), (Fraction(1, 4), AgeBucket.MID))


def age_bucket(unit: AgedUnit) -> AgeBucket:
    """Exact bucket by elapsed shelf-life fraction; bounds inclusive."""
    checked_aged(unit)
    elapsed = Fraction(unit.age_days, unit.shelf_life_days)
    for bound, bucket in _BUCKET_BOUNDS:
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


__all__ = [
    "MAX_LEAD_DAYS", "MAX_REVIEW_DAYS", "SERVICE_LEVEL_Z", "AgeBucket", "AgeProfile",
    "AgedUnit", "CandidateResult", "DemandStats", "ParLevel", "PolicyCandidate",
    "PolicySimulation", "SimulationDay", "StockAssessment", "SubstitutionCover",
    "age_bucket", "age_profile", "assess_stock", "ceil_sqrt", "checked_aged",
    "checked_demand", "demand_stats", "par_level", "rank_candidates", "safety_stock",
    "service_level_z", "simulate_policy", "substitution_cover",
]
