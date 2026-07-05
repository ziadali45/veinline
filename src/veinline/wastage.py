"""Wastage targets and Pareto analysis.

Reasons and events live in veinline.wastage_events and are
re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.billing import require_minor_units
from veinline.blood import ComponentType
from veinline.failures import reject
from veinline.forecasting import checked_units
from veinline.validation import (
    ParseableEnum,
)
from veinline.wastage_risk import (
    HIGH_RISK_SHARE,
    MAX_RISK_HORIZON_DAYS,
    ExpiringUnit,
    ExpiryRiskBand,
    ExpiryRiskCell,
    expiry_risk,
)

__all__ = [
    "DEFAULT_TARGETS",
    "HIGH_RISK_SHARE",
    "MAX_RISK_HORIZON_DAYS",
    "MAX_WASTED_VOLUME_ML",
    "VITAL_FEW_SHARE",
    "ExpiringUnit",
    "ExpiryRiskBand",
    "ExpiryRiskCell",
    "expiry_risk",
]



from veinline.wastage_events import (
    DEFAULT_UNIT_COST_MINOR,
    MAX_WASTED_VOLUME_ML,
    ReasonCategory,
    WastageEvent,
    WastageReason,
    validate_wastage_event,
    wastage_share,
)

__all__ = [
    "DEFAULT_TARGETS",
    "DEFAULT_UNIT_COST_MINOR",
    "MAX_WASTED_VOLUME_ML",
    "VITAL_FEW_SHARE",
    "ParetoRow",
    "RateCell",
    "ReasonCategory",
    "TargetAssessment",
    "TargetBand",
    "WastageEvent",
    "WastageReason",
    "WastageTarget",
    "assess_target",
    "avoidable_share",
    "cost_of_wastage",
    "pareto",
    "target_for",
    "validate_wastage_event",
    "vital_few",
    "wastage_share",
]

@dataclass(frozen=True)
class RateCell:
    """Wasted against issued for one slice of the service.

    ``dimension`` names the slicing (component, group, site,
    period, or overall) and ``key`` the slice within it, so one
    shape carries every breakdown a summary reports.
    """

    dimension: str
    key: str
    wasted: int
    issued: int
    cost_minor: int = 0

    @property
    def resolved(self) -> int:
        return self.wasted + self.issued

    @property
    def rate(self) -> Fraction | None:
        return wastage_share(wasted=self.wasted, issued=self.issued)

    @property
    def mean_cost_minor(self) -> Fraction | None:
        """Exact mean cost per wasted unit; ``None`` when none wasted."""
        return None if self.wasted == 0 else Fraction(self.cost_minor, self.wasted)


class TargetBand(ParseableEnum):
    """Where a rate sits against its target: inside, near, or over."""

    WITHIN = "within"
    WARNING = "warning"
    BREACH = "breach"
    NO_DATA = "no_data"


@dataclass(frozen=True)
class WastageTarget:
    """A component's wastage ceiling and the warning line under it.

    At or below ``warning_rate`` is within target; above it up to
    ``max_rate`` warns; above ``max_rate`` breaches. The warning
    line makes drift toward the ceiling visible before crossing.
    """

    component_type: ComponentType
    warning_rate: Fraction
    max_rate: Fraction

    def __post_init__(self) -> None:
        for name, rate in (("warning_rate", self.warning_rate),
                           ("max_rate", self.max_rate)):
            if not isinstance(rate, Fraction) or not 0 <= rate <= 1:
                reject(f"{name} must be a fraction in [0, 1]", f"bad_{name}")
        if self.warning_rate >= self.max_rate:
            reject("warning rate must sit below the maximum rate",
                   "warning_not_below_maximum")


# Service-policy ceilings. Platelets live seven days against
# unpredictable demand, so theirs is loosest; frozen components
# keep a year and should almost never waste, so theirs are tightest.
_TARGET_RATES: dict[ComponentType, tuple[Fraction, Fraction]] = {
    ComponentType.WHOLE_BLOOD: (Fraction(3, 100), Fraction(1, 20)),
    ComponentType.RED_CELLS: (Fraction(3, 100), Fraction(1, 20)),
    ComponentType.PLASMA: (Fraction(1, 100), Fraction(1, 50)),
    ComponentType.PLATELETS: (Fraction(2, 25), Fraction(3, 25)),
    ComponentType.CRYOPRECIPITATE: (Fraction(1, 100), Fraction(1, 50)),
}
DEFAULT_TARGETS = {component: WastageTarget(component, warning, maximum)
                   for component, (warning, maximum) in _TARGET_RATES.items()}


def target_for(component_type: ComponentType) -> WastageTarget:
    return DEFAULT_TARGETS[component_type]


@dataclass(frozen=True)
class TargetAssessment:
    """One rate judged against one target, excess stated exactly."""

    target: WastageTarget
    rate: Fraction | None
    band: TargetBand
    excess: Fraction | None  # rate - max_rate when breaching, else None

    @property
    def component_type(self) -> ComponentType:
        return self.target.component_type

    @property
    def warning_rate(self) -> Fraction:
        return self.target.warning_rate

    @property
    def max_rate(self) -> Fraction:
        return self.target.max_rate

    @property
    def breached(self) -> bool:
        return self.band is TargetBand.BREACH


def assess_target(rate: Fraction | None, target: WastageTarget) -> TargetAssessment:
    """Band ``rate`` against ``target``; no rate is ``no_data``."""
    if rate is not None and not 0 <= rate <= 1:
        reject("wastage rate must be a fraction in [0, 1]", "bad_wastage_rate")
    if rate is None:
        band, excess = TargetBand.NO_DATA, None
    elif rate > target.max_rate:
        band, excess = TargetBand.BREACH, rate - target.max_rate
    elif rate > target.warning_rate:
        band, excess = TargetBand.WARNING, None
    else:
        band, excess = TargetBand.WITHIN, None
    return TargetAssessment(target, rate, band, excess)


@dataclass(frozen=True)
class ParetoRow:
    """One root cause's share of all wastage, cumulative in rank order."""

    reason: WastageReason
    units: int
    share: Fraction
    cumulative_share: Fraction
    cost_minor: int
    cost_share: Fraction | None  # None when total cost is zero


def pareto(counts: dict[WastageReason, tuple[int, int]]) -> tuple[ParetoRow, ...]:
    """Rank reasons by units wasted, exact shares, ties by reason name.

    ``counts`` maps reason to (units, cost_minor). Zero-unit
    reasons are omitted; an empty or all-zero map ranks nothing.
    Shares are of wasted units, so they sum to exactly 1.
    """
    for reason, (units, cost) in counts.items():
        checked_units(units, f"{reason.value}_units")
        require_minor_units(cost, f"{reason.value}_cost_minor")
    ranked = sorted(((reason, units, cost) for reason, (units, cost) in counts.items()
                     if units > 0), key=lambda row: (-row[1], row[0].value))
    total_units = sum(units for _, units, _ in ranked)
    total_cost = sum(cost for _, _, cost in ranked)
    rows: list[ParetoRow] = []
    running = 0
    for reason, units, cost in ranked:
        running += units
        rows.append(ParetoRow(
            reason, units, Fraction(units, total_units),
            Fraction(running, total_units), cost,
            Fraction(cost, total_cost) if total_cost else None))
    return tuple(rows)


VITAL_FEW_SHARE = Fraction(4, 5)


def vital_few(rows: tuple[ParetoRow, ...],
              share: Fraction = VITAL_FEW_SHARE) -> tuple[ParetoRow, ...]:
    """Smallest ranked prefix reaching ``share`` of all wastage.

    These are the causes a corrective programme attacks first;
    the tail below them is managed by the vital few shrinking.
    """
    if not isinstance(share, Fraction) or not 0 < share <= 1:
        reject("vital-few share must be a fraction in (0, 1]", "bad_vital_share")
    chosen: list[ParetoRow] = []
    for row in rows:
        chosen.append(row)
        if row.cumulative_share >= share:
            break
    return tuple(chosen)


def avoidable_share(counts: dict[WastageReason, tuple[int, int]]) -> Fraction | None:
    """Exact share of wasted units the service could have prevented."""
    total = sum(units for units, _ in counts.values())
    if total == 0:
        return None
    avoidable = sum(units for reason, (units, _) in counts.items() if reason.avoidable)
    return Fraction(avoidable, total)


def cost_of_wastage(events: tuple[WastageEvent, ...]) -> int:
    """Total replacement cost of ``events``, exact minor units."""
    return sum(event.unit_cost_minor for event in events)

