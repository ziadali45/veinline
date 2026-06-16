"""Wastage expiry-risk cells by component, group, and site.

Split from veinline.wastage, which keeps events, targets, and
Pareto analysis and re-exports these names."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.forecasting import checked_daily
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_int_range


@dataclass(frozen=True)
class ExpiringUnit:
    """One live unit on the shelf, for expiry-risk forecasting."""

    unit_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    expires_at: datetime
    location_id: str | None = None


class ExpiryRiskBand(ParseableEnum):
    """How much of a cell's expiring stock demand cannot absorb."""

    NONE = "none"
    WATCH = "watch"
    HIGH = "high"


# Expected waste above a quarter of the expiring stock is high
# risk; any expected waste at all is worth watching.
HIGH_RISK_SHARE = Fraction(1, 4)
MAX_RISK_HORIZON_DAYS = 366


@dataclass(frozen=True)
class ExpiryRiskCell:
    """Units expiring inside the horizon against forecast demand.

    ``expected_waste`` is exact and fractional: demand is a daily
    rate, so three units against five-halves expected demand is
    half a unit of expected waste, stated as such rather than
    rounded into a false whole. ``at_risk_units`` counts whole
    units whose FEFO position demand cannot reach before expiry.
    """

    component_type: ComponentType
    blood_group: BloodGroup
    expiring_units: int
    already_expired: int
    daily_demand: Fraction
    expected_demand: Fraction  # over the whole horizon
    expected_waste: Fraction
    at_risk_units: int
    earliest_expiry: datetime | None
    unit_ids: tuple[str, ...]  # expiring units, FEFO order

    @property
    def waste_share(self) -> Fraction | None:
        if self.expiring_units == 0:
            return None
        return self.expected_waste / self.expiring_units

    @property
    def band(self) -> ExpiryRiskBand:
        if self.expected_waste == 0 and self.already_expired == 0:
            return ExpiryRiskBand.NONE
        share = self.waste_share
        if self.already_expired or (share is not None and share > HIGH_RISK_SHARE):
            return ExpiryRiskBand.HIGH
        return ExpiryRiskBand.WATCH

    @property
    def flagged(self) -> bool:
        return self.band is not ExpiryRiskBand.NONE


def expiry_risk(units: Sequence[ExpiringUnit], *,
                daily_demand: Mapping[tuple[ComponentType, BloodGroup], Fraction],
                at: datetime, horizon_days: int) -> tuple[ExpiryRiskCell, ...]:
    """Forecast expiry waste per component/group cell, FEFO-exact.

    A unit counts when it expires at or before ``at + horizon``;
    already-expired units still on the shelf count separately and
    as certain waste. Within a cell, units are taken FEFO: the
    k-th unit is reachable only if expected demand before its own
    expiry reaches k, so expected waste is the largest shortfall
    over every prefix, never below zero. Cells with nothing
    expiring are omitted; flagged cells sort first.
    """
    require_aware(at, message="at must carry a timezone")
    horizon = require_int_range(horizon_days, "horizon_days", minimum=1,
                                maximum=MAX_RISK_HORIZON_DAYS)
    deadline = at + timedelta(days=horizon)
    cells: dict[tuple[ComponentType, BloodGroup], list[ExpiringUnit]] = {}
    for unit in units:
        require_aware(unit.expires_at, message="expires_at must carry a timezone")
        if unit.expires_at <= deadline:
            cells.setdefault((unit.component_type, unit.blood_group), []).append(unit)
    assessed = [_risk_cell(key, sorted(cell, key=lambda u: (u.expires_at, u.unit_id)),
                           daily_demand.get(key, Fraction(0)), at, horizon)
                for key, cell in cells.items()]
    return tuple(sorted(assessed, key=lambda c: (not c.flagged, -c.expected_waste,
                                                 c.component_type.value,
                                                 c.blood_group.value)))


def _risk_cell(key: tuple[ComponentType, BloodGroup], fefo: list[ExpiringUnit],
               daily: Fraction, at: datetime, horizon_days: int) -> ExpiryRiskCell:
    checked_daily(daily)
    already = sum(1 for unit in fefo if unit.expires_at <= at)
    # Demand before a past expiry is zero, never negative.
    shortfalls = [Fraction(position) - daily * max(Fraction(0), _days_until(at, unit.expires_at))
                  for position, unit in enumerate(fefo, start=1)]
    expected_waste = max([Fraction(0), *shortfalls])
    at_risk = sum(1 for shortfall in shortfalls if shortfall > 0)
    return ExpiryRiskCell(
        key[0], key[1], len(fefo), already, daily, daily * horizon_days,
        expected_waste, at_risk, fefo[0].expires_at,
        tuple(unit.unit_id for unit in fefo))


def _days_until(at: datetime, moment: datetime) -> Fraction:
    """Exact days from ``at`` to ``moment``; negative once past."""
    delta = moment - at
    seconds = delta.days * 86_400 + delta.seconds
    return Fraction(seconds, 86_400) + Fraction(delta.microseconds, 86_400_000_000)
