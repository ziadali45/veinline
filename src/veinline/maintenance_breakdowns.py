"""Equipment breakdowns, downtime, and exact reliability.

Breakdowns ledger downtime in whole minutes -- sub-minute residue
is refused, never rounded -- and reliability is exact ``Fraction``
arithmetic over a window: MTBF is uptime per failure, MTTR is
downtime per closed failure so a still-open breakdown cannot
flatter the repair time, and availability is uptime over capacity.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction

from veinline import validation as v
from veinline.failures import reject
from veinline.timeutil import require_all_aware


class FailureMode(v.ParseableEnum):
    MECHANICAL = "mechanical"
    ELECTRICAL = "electrical"
    REFRIGERATION = "refrigeration"
    SENSOR = "sensor"
    SOFTWARE = "software"
    POWER = "power"
    OTHER = "other"


class BreakdownSeverity(v.ParseableEnum):
    MINOR = "minor"
    MAJOR = "major"
    CRITICAL = "critical"


def whole_minutes(start: datetime, end: datetime, field: str) -> int:
    """Exact minutes between instants; sub-minute residue is refused."""
    seconds = (end - start).total_seconds()
    if seconds < 0 or seconds % 60:
        reject(f"{field} must be a whole number of minutes after its start",
               f"{field}_not_whole_minutes")
    return int(seconds // 60)


@dataclass(frozen=True)
class Breakdown:
    """One failure: reported, responded to, and restored (or still open)."""

    breakdown_id: str
    equipment_id: str
    failure_mode: FailureMode
    severity: BreakdownSeverity
    reported_at: datetime
    responded_at: datetime | None
    restored_at: datetime | None
    root_cause: str
    actor: str
    notes: str = ""

    @property
    def is_open(self) -> bool:
        return self.restored_at is None

    def downtime_minutes(self, until: datetime) -> int:
        """Downtime to restoration, or to ``until`` while still open."""
        return whole_minutes(self.reported_at, self.restored_at or until, "downtime")

    def response_minutes(self) -> int | None:
        if self.responded_at is None:
            return None
        return whole_minutes(self.reported_at, self.responded_at, "response")


def validate_breakdown(breakdown: Breakdown) -> Breakdown:
    """Ordering and root-cause rules; a major failure is explained."""
    require_all_aware(breakdown.reported_at,
                      *[moment for moment in (breakdown.responded_at, breakdown.restored_at)
                        if moment is not None])
    if breakdown.responded_at is not None:
        whole_minutes(breakdown.reported_at, breakdown.responded_at, "response")
    if breakdown.restored_at is not None:
        if breakdown.restored_at <= breakdown.reported_at:
            reject("restored_at must be after reported_at", "restored_not_after_reported")
        whole_minutes(breakdown.reported_at, breakdown.restored_at, "downtime")
        if breakdown.responded_at is not None \
                and breakdown.responded_at > breakdown.restored_at:
            reject("responded_at cannot be after restored_at", "responded_after_restored")
        if breakdown.severity is not BreakdownSeverity.MINOR \
                and not breakdown.root_cause.strip():
            reject("a restored major or critical breakdown records its root cause",
                   "root_cause_required")
    return v.cleaned_record(breakdown, breakdown_id=v.require_identifier,
                          equipment_id=v.require_identifier, actor=v.require_text,
                          root_cause=breakdown.root_cause.strip())


def breakdowns_overlap(first: Breakdown, second: Breakdown) -> bool:
    """Same asset down twice at once is one breakdown, not two."""
    if first.equipment_id != second.equipment_id:
        return False
    far = datetime.max.replace(tzinfo=timezone.utc)
    return (first.reported_at < (second.restored_at or far)
            and second.reported_at < (first.restored_at or far))


@dataclass(frozen=True)
class Reliability:
    """Exact MTBF/MTTR/availability over a window, in minutes."""

    failures: int
    open_failures: int
    downtime_minutes: int
    window_minutes: int
    capacity_minutes: int
    mtbf_minutes: Fraction | None
    mttr_minutes: Fraction | None
    availability: Fraction


def reliability(breakdowns: tuple[Breakdown, ...], window_start: datetime,
                window_end: datetime, *, assets: int = 1) -> Reliability:
    """Fleet reliability: capacity is ``assets`` times the window.

    MTBF is uptime per failure; MTTR is downtime per *closed*
    failure, so a still-open breakdown cannot flatter the repair
    time. Availability is uptime over capacity. All exact.
    """
    require_all_aware(window_start, window_end)
    if assets < 1:
        reject("assets must be at least 1", "assets_out_of_range")
    window = whole_minutes(window_start, window_end, "window")
    if window == 0:
        reject("the reliability window must not be empty", "window_empty")
    for breakdown in breakdowns:
        if not window_start <= breakdown.reported_at < window_end:
            reject(f"breakdown {breakdown.breakdown_id} was reported outside the window",
                   "breakdown_outside_window")
    downtime = sum(item.downtime_minutes(window_end) for item in breakdowns)
    capacity = window * assets
    if downtime > capacity:
        reject("downtime exceeds the window capacity", "downtime_exceeds_capacity")
    closed = [item for item in breakdowns if not item.is_open]
    return Reliability(
        failures=len(breakdowns), open_failures=len(breakdowns) - len(closed),
        downtime_minutes=downtime, window_minutes=window, capacity_minutes=capacity,
        mtbf_minutes=Fraction(capacity - downtime, len(breakdowns)) if breakdowns else None,
        mttr_minutes=(Fraction(sum(item.downtime_minutes(window_end) for item in closed),
                               len(closed)) if closed else None),
        availability=Fraction(capacity - downtime, capacity))


def _downtime_by(breakdowns: tuple[Breakdown, ...], window_end: datetime,
                 key: Callable[[Breakdown], str]) -> dict[str, int]:
    """Downtime minutes grouped by one breakdown attribute."""
    grouped: dict[str, int] = {}
    for item in breakdowns:
        grouped[key(item)] = grouped.get(key(item), 0) + item.downtime_minutes(window_end)
    return grouped


@dataclass(frozen=True)
class DowntimeImpact:
    """What downtime cost: minutes by severity/mode and exact money."""

    downtime_minutes: int
    by_severity: dict[str, int]
    by_failure_mode: dict[str, int]
    lost_capacity: Fraction
    cost_minor: Fraction


def downtime_impact(breakdowns: tuple[Breakdown, ...], window_start: datetime,
                    window_end: datetime, *, assets: int = 1,
                    cost_per_hour_minor: int = 0) -> DowntimeImpact:
    """Downtime priced exactly; a negative hourly cost is refused."""
    if cost_per_hour_minor < 0:
        reject("cost_per_hour_minor must not be negative", "cost_out_of_range")
    figures = reliability(breakdowns, window_start, window_end, assets=assets)
    by_severity = _downtime_by(breakdowns, window_end, lambda item: item.severity.value)
    by_mode = _downtime_by(breakdowns, window_end, lambda item: item.failure_mode.value)
    return DowntimeImpact(figures.downtime_minutes, by_severity, by_mode,
                          Fraction(figures.downtime_minutes, figures.capacity_minutes),
                          Fraction(figures.downtime_minutes * cost_per_hour_minor, 60))

