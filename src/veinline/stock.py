"""Expiry horizons, FEFO ordering, and stock-level assessment.

Pure functions over stock facts: the repository supplies counts and
unit rows, this module decides buckets, order, and shortage arithmetic
so the rules are testable without a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from veinline.blood import BloodGroup, ComponentType
from veinline.placement import StockUnit


def fefo_key(unit: StockUnit) -> tuple[datetime, str]:
    """First-expiry-first-out order; unit id breaks ties deterministically."""
    return (unit.expires_at, unit.unit_id)


class ExpiryHorizon(Enum):
    EXPIRED = "expired"
    WITHIN_24H = "within_24h"
    WITHIN_72H = "within_72h"
    WITHIN_7D = "within_7d"
    LATER = "later"


_HORIZON_LIMITS: tuple[tuple[timedelta, ExpiryHorizon], ...] = (
    (timedelta(hours=24), ExpiryHorizon.WITHIN_24H),
    (timedelta(hours=72), ExpiryHorizon.WITHIN_72H),
    (timedelta(days=7), ExpiryHorizon.WITHIN_7D),
)


def expiry_horizon(expires_at: datetime, *, now: datetime) -> ExpiryHorizon:
    """Bucket an expiry instant; bucket upper bounds are inclusive.

    A unit expiring exactly at ``now`` is already expired: it must not
    be issued at or after its expiry instant.
    """
    if expires_at <= now:
        return ExpiryHorizon.EXPIRED
    for limit, horizon in _HORIZON_LIMITS:
        if expires_at <= now + limit:
            return horizon
    return ExpiryHorizon.LATER


@dataclass(frozen=True)
class StockCell:
    component_type: ComponentType
    blood_group: BloodGroup
    available: int
    target: int

    @property
    def shortage(self) -> int:
        return max(0, self.target - self.available)

    @property
    def surplus(self) -> int:
        return max(0, self.available - self.target)


@dataclass(frozen=True)
class StockAssessment:
    cells: tuple[StockCell, ...]

    @property
    def has_shortage(self) -> bool:
        return any(cell.shortage > 0 for cell in self.cells)

    @property
    def total_shortage(self) -> int:
        return sum(cell.shortage for cell in self.cells)

    @property
    def total_surplus(self) -> int:
        return sum(cell.surplus for cell in self.cells)

    @property
    def status(self) -> str:
        if self.has_shortage:
            return "shortage"
        if self.total_surplus > 0:
            return "surplus"
        return "balanced"


def assess_stock(
    available: dict[tuple[ComponentType, BloodGroup], int],
    targets: dict[tuple[ComponentType, BloodGroup], int],
) -> StockAssessment:
    """Compare issuable counts against targets, cell by cell.

    Only targeted cells are assessed: an untargeted cell is unmanaged,
    not automatically in shortage. Cells sort by type then group so
    reports are stable.
    """
    cells = tuple(
        StockCell(
            component_type=component,
            blood_group=group,
            available=available.get((component, group), 0),
            target=target,
        )
        for (component, group), target in sorted(
            targets.items(), key=lambda item: (item[0][0].value, item[0][1].value)
        )
    )
    return StockAssessment(cells=cells)
