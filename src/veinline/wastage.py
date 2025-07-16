"""Blood wastage: why units are lost, how often, and at what cost.

Each loss is recorded with a root-cause reason, separating losses
the service can prevent from losses it cannot. Rates are exact
``Fraction`` shares of resolved units (wasted over wasted plus
issued); costs are integer minor units. No resolved units means
rate ``None``, never zero: no evidence is not success.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.billing import require_minor_units
from veinline.blood import BloodGroup, ComponentType
from veinline.failures import reject
from veinline.forecasting import checked_daily, checked_units
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    parse_enum,
    require_identifier,
    require_int_range,
    require_optional_identifier,
)


class ReasonCategory(ParseableEnum):
    """The family a root cause belongs to, for Pareto roll-up."""

    EXPIRY = "expiry"
    COLD_CHAIN = "cold_chain"
    HANDLING = "handling"
    CLINICAL = "clinical"
    QUALITY = "quality"
    ADMINISTRATIVE = "administrative"


class WastageReason(ParseableEnum):
    """Why one unit was wasted; the root cause, not the outcome.

    ``expired`` is a unit that reached its expiry unused.
    ``outdated_stock`` is younger than expiry but too old for the
    clinical use it was held for (a neonatal unit past its fresh
    window, say) -- a stock-rotation failure, not a calendar one.
    ``clinical_discard`` is a unit sent out in good faith and
    discarded by the clinical team (spiked and unused, patient
    deteriorated); ``broken`` is physical damage in handling.
    """

    EXPIRED = "expired"
    OUTDATED_STOCK = "outdated_stock"
    TEMPERATURE_EXCURSION = "temperature_excursion"
    TRANSPORT_FAILURE = "transport_failure"
    BROKEN = "broken"
    CLINICAL_DISCARD = "clinical_discard"
    REACTIVE_TEST = "reactive_test"
    QUALITY_FAILURE = "quality_failure"
    LABELLING_ERROR = "labelling_error"
    OTHER = "other"

    @classmethod
    def parse(cls, text: str) -> WastageReason:
        return parse_enum(cls, text, field="reason")

    @property
    def category(self) -> ReasonCategory:
        return _REASON_FACTS[self][0]

    @property
    def avoidable(self) -> bool:
        """True when better stock or process control prevents it.

        Reactive and quality failures are the testing system doing
        its job, and a clinical discard follows a clinical decision
        the service does not own; the rest are service losses.
        ``other`` counts avoidable until explained otherwise, so an
        unexplained loss never flatters the avoidable share.
        """
        return _REASON_FACTS[self][1]


_REASON_FACTS: dict[WastageReason, tuple[ReasonCategory, bool]] = {
    WastageReason.EXPIRED: (ReasonCategory.EXPIRY, True),
    WastageReason.OUTDATED_STOCK: (ReasonCategory.EXPIRY, True),
    WastageReason.TEMPERATURE_EXCURSION: (ReasonCategory.COLD_CHAIN, True),
    WastageReason.TRANSPORT_FAILURE: (ReasonCategory.COLD_CHAIN, True),
    WastageReason.BROKEN: (ReasonCategory.HANDLING, True),
    WastageReason.CLINICAL_DISCARD: (ReasonCategory.CLINICAL, False),
    WastageReason.REACTIVE_TEST: (ReasonCategory.QUALITY, False),
    WastageReason.QUALITY_FAILURE: (ReasonCategory.QUALITY, False),
    WastageReason.LABELLING_ERROR: (ReasonCategory.ADMINISTRATIVE, True),
    WastageReason.OTHER: (ReasonCategory.ADMINISTRATIVE, True),
}

# Replacement cost per wasted unit when the operator does not state
# one, in minor units: collection, testing, and preparation rolled
# into one service-policy figure per component. Platelets carry the
# apheresis session; cryoprecipitate is a small pooled fraction.
DEFAULT_UNIT_COST_MINOR: dict[ComponentType, int] = {
    ComponentType.WHOLE_BLOOD: 12_000,
    ComponentType.RED_CELLS: 15_000,
    ComponentType.PLASMA: 9_000,
    ComponentType.PLATELETS: 35_000,
    ComponentType.CRYOPRECIPITATE: 6_000,
}

MAX_WASTED_VOLUME_ML = 2_000


@dataclass(frozen=True)
class WastageEvent:
    """One unit lost, mirroring its stored row.

    Component, group, volume, and site are copied from the unit at
    recording time: the event must still describe the loss after
    the unit row moves on, and a site rate must not change because
    a location was renamed. ``location_id`` is the site the unit
    was wasted at, or ``None`` when it was not in a tracked store.
    """

    event_id: str
    unit_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    location_id: str | None
    reason: WastageReason
    wasted_at: datetime
    recorded_by: str
    volume_ml: int
    unit_cost_minor: int
    notes: str = ""

    @property
    def category(self) -> ReasonCategory:
        return self.reason.category

    @property
    def avoidable(self) -> bool:
        return self.reason.avoidable


def validate_wastage_event(event: WastageEvent) -> WastageEvent:
    """Return the event cleaned, refusing unexplained ``other``."""
    require_aware(event.wasted_at, message="wasted_at must carry a timezone")
    notes = event.notes.strip()
    if event.reason is WastageReason.OTHER and not notes:
        reject("wastage reason 'other' requires explanatory notes",
               "wastage_notes_required")
    return replace(
        event,
        event_id=require_identifier(event.event_id, "event_id"),
        unit_id=require_identifier(event.unit_id, "unit_id"),
        location_id=require_optional_identifier(event.location_id, "location_id"),
        recorded_by=require_identifier(event.recorded_by, "recorded_by"),
        volume_ml=require_int_range(event.volume_ml, "volume_ml", minimum=1,
                                    maximum=MAX_WASTED_VOLUME_ML),
        unit_cost_minor=require_minor_units(event.unit_cost_minor, "unit_cost_minor"),
        notes=notes)


def wastage_share(*, wasted: int, issued: int) -> Fraction | None:
    """Exact share of resolved units wasted; ``None`` if none resolved.

    Resolved means the unit left stock one way or the other --
    issued to a hospital or wasted -- so the share is in [0, 1]
    and comparable across components, groups, sites, and periods.
    """
    checked_units(wasted, "wasted")
    checked_units(issued, "issued")
    resolved = wasted + issued
    return None if resolved == 0 else Fraction(wasted, resolved)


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
DEFAULT_TARGETS: dict[ComponentType, WastageTarget] = {
    ComponentType.WHOLE_BLOOD: WastageTarget(
        ComponentType.WHOLE_BLOOD, Fraction(3, 100), Fraction(1, 20)),
    ComponentType.RED_CELLS: WastageTarget(
        ComponentType.RED_CELLS, Fraction(3, 100), Fraction(1, 20)),
    ComponentType.PLASMA: WastageTarget(
        ComponentType.PLASMA, Fraction(1, 100), Fraction(1, 50)),
    ComponentType.PLATELETS: WastageTarget(
        ComponentType.PLATELETS, Fraction(2, 25), Fraction(3, 25)),
    ComponentType.CRYOPRECIPITATE: WastageTarget(
        ComponentType.CRYOPRECIPITATE, Fraction(1, 100), Fraction(1, 50)),
}


def target_for(component_type: ComponentType) -> WastageTarget:
    return DEFAULT_TARGETS[component_type]


@dataclass(frozen=True)
class TargetAssessment:
    """One rate judged against one target, excess stated exactly."""

    component_type: ComponentType
    rate: Fraction | None
    band: TargetBand
    warning_rate: Fraction
    max_rate: Fraction
    excess: Fraction | None  # rate - max_rate when breaching, else None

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
    return TargetAssessment(target.component_type, rate, band,
                            target.warning_rate, target.max_rate, excess)


@dataclass(frozen=True)
class ParetoRow:
    """One root cause's share of all wastage, cumulative in rank order."""

    reason: WastageReason
    units: int
    share: Fraction
    cumulative_share: Fraction
    cost_minor: int
    cost_share: Fraction | None  # None when total cost is zero

    @property
    def category(self) -> ReasonCategory:
        return self.reason.category

    @property
    def avoidable(self) -> bool:
        return self.reason.avoidable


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
