"""Equipment maintenance management beyond the asset register.

The register (``equipment``) says when a check falls due; this area
plans the recurring work behind those dates; schedules and
calibration live in ``veinline.maintenance_schedules`` and are
re-exported here. Breakdowns ledger downtime exactly
(whole minutes, ``Fraction`` reliability), spare parts are held
against the class they fit, and service contracts are judged on
response time and preventive visits actually delivered.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from fractions import Fraction

from veinline import validation as v
from veinline.equipment import EquipmentKind
from veinline.failures import reject
from veinline.maintenance_schedules import (
    CALIBRATION_INTERVAL_DAYS,
    DUE_SOON_DAYS,
    GRACE_DAYS,
    PREVENTIVE_INTERVAL_DAYS,
    CalibrationStanding,
    MaintenanceCompletion,
    MaintenanceSchedule,
    MaintenanceTaskKind,
    ScheduleStanding,
    ScheduleState,
    build_schedule,
    calibration_report,
    interval_days,
    overdue_fraction,
    schedule_standing,
    schedule_state,
    validate_completion,
    validate_schedule,
)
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
    by_severity: dict[str, int] = {}
    by_mode: dict[str, int] = {}
    for item in breakdowns:
        minutes = item.downtime_minutes(window_end)
        by_severity[item.severity.value] = by_severity.get(item.severity.value, 0) + minutes
        by_mode[item.failure_mode.value] = by_mode.get(item.failure_mode.value, 0) + minutes
    return DowntimeImpact(figures.downtime_minutes, by_severity, by_mode,
                          Fraction(figures.downtime_minutes, figures.capacity_minutes),
                          Fraction(figures.downtime_minutes * cost_per_hour_minor, 60))



class StockState(v.ParseableEnum):
    OK = "ok"
    LOW = "low"
    OUT = "out"


@dataclass(frozen=True)
class SparePart:
    """A part held for one equipment class, against a reorder level."""

    part_id: str
    equipment_kind: EquipmentKind
    part_code: str
    description: str
    quantity_on_hand: int
    reorder_level: int
    unit_cost_minor: int
    lead_time_days: int
    actor: str
    notes: str = ""

    @property
    def stock_state(self) -> StockState:
        if self.quantity_on_hand == 0:
            return StockState.OUT
        return StockState.LOW if self.quantity_on_hand <= self.reorder_level else StockState.OK

    @property
    def suggested_order(self) -> int:
        """Units to reach twice the reorder level plus one, else zero."""
        if self.stock_state is StockState.OK:
            return 0
        return 2 * self.reorder_level + 1 - self.quantity_on_hand

    @property
    def stock_value_minor(self) -> int:
        return self.quantity_on_hand * self.unit_cost_minor


def _require_ranges(*specs: tuple[int, str, int, int]) -> None:
    for value, field, low, high in specs:
        v.require_int_range(value, field, minimum=low, maximum=high)


def validate_spare_part(part: SparePart) -> SparePart:
    _require_ranges((part.quantity_on_hand, "quantity_on_hand", 0, 100000),
                    (part.reorder_level, "reorder_level", 0, 10000),
                    (part.unit_cost_minor, "unit_cost_minor", 0, 100000000),
                    (part.lead_time_days, "lead_time_days", 0, 365))
    return v.cleaned_record(part, part_id=v.require_identifier, part_code=v.require_identifier,
                          description=v.require_text, actor=v.require_text)


@dataclass(frozen=True)
class SparePartUse:
    """Parts consumed answering one breakdown."""

    use_id: str
    part_id: str
    breakdown_id: str
    quantity: int
    used_at: datetime
    actor: str
    notes: str = ""


def validate_part_use(use: SparePartUse) -> SparePartUse:
    require_all_aware(use.used_at)
    v.require_int_range(use.quantity, "quantity", minimum=1, maximum=10000)
    return v.cleaned_record(use, use_id=v.require_identifier, part_id=v.require_identifier,
                          breakdown_id=v.require_identifier, actor=v.require_text)


CONTRACT_EXPIRING_DAYS = 30


class CoverageLevel(v.ParseableEnum):
    PARTS_ONLY = "parts_only"
    PARTS_AND_LABOUR = "parts_and_labour"
    FULL = "full"


class ContractState(v.ParseableEnum):
    NOT_STARTED = "not_started"
    ACTIVE = "active"
    EXPIRING = "expiring"
    EXPIRED = "expired"


@dataclass(frozen=True)
class ServiceContract:
    """Cover for one asset: response promise and preventive visits."""

    contract_id: str
    equipment_id: str
    provider: str
    coverage_level: CoverageLevel
    starts_on: date
    ends_on: date
    response_hours: int
    preventive_visits_per_year: int
    annual_cost_minor: int
    actor: str
    notes: str = ""

    def state(self, on: date) -> ContractState:
        if on < self.starts_on:
            return ContractState.NOT_STARTED
        if on > self.ends_on:
            return ContractState.EXPIRED
        return (ContractState.EXPIRING if (self.ends_on - on).days <= CONTRACT_EXPIRING_DAYS
                else ContractState.ACTIVE)

    def covers(self, on: date) -> bool:
        return self.starts_on <= on <= self.ends_on


def validate_contract(contract: ServiceContract) -> ServiceContract:
    if contract.ends_on <= contract.starts_on:
        reject("ends_on must be after starts_on", "contract_end_not_after_start")
    _require_ranges((contract.response_hours, "response_hours", 1, 720),
                    (contract.preventive_visits_per_year, "preventive_visits_per_year", 0, 52),
                    (contract.annual_cost_minor, "annual_cost_minor", 0, 1000000000))
    return v.cleaned_record(contract, contract_id=v.require_identifier,
                          equipment_id=v.require_identifier, provider=v.require_text,
                          actor=v.require_text)


@dataclass(frozen=True)
class ContractCompliance:
    """A contract judged: response breaches and visits delivered."""

    contract: ServiceContract
    state: ContractState
    breakdowns: int
    response_breaches: int
    response_compliance: Fraction | None
    expected_visits: Fraction
    completed_visits: int
    visit_compliance: Fraction | None
    compliant: bool


def contract_compliance(contract: ServiceContract, breakdowns: tuple[Breakdown, ...],
                        completed_visits: int, on: date) -> ContractCompliance:
    """Exact compliance to ``on``; unanswered breakdowns breach response.

    Expected visits pro-rate the annual promise over elapsed cover
    (capped at the contract end); visit compliance caps at 1, so
    extra visits cannot bank credit against a later shortfall.
    """
    if completed_visits < 0:
        reject("completed_visits must not be negative", "visits_out_of_range")
    covered = [item for item in breakdowns if item.equipment_id == contract.equipment_id
               and contract.covers(item.reported_at.date()) and item.reported_at.date() <= on]
    limit = contract.response_hours * 60
    breaches = 0
    for item in covered:
        response = item.response_minutes()
        breaches += response is None or response > limit
    elapsed = max(0, (min(on, contract.ends_on) - contract.starts_on).days + 1) \
        if on >= contract.starts_on else 0
    expected = Fraction(contract.preventive_visits_per_year * elapsed, 365)
    visits = None if expected == 0 else min(Fraction(1), Fraction(completed_visits, 1) / expected)
    state = contract.state(on)
    return ContractCompliance(
        contract, state, len(covered), breaches,
        Fraction(len(covered) - breaches, len(covered)) if covered else None,
        expected, completed_visits, visits,
        state in (ContractState.ACTIVE, ContractState.EXPIRING) and breaches == 0
        and (visits is None or visits >= 1))


@dataclass(frozen=True)
class MaintenanceSummary:
    """The whole maintenance position on a date, over a window."""

    on: date
    window_days: int
    schedules: tuple[ScheduleStanding, ...]
    calibration: tuple[CalibrationStanding, ...]
    reliability: Reliability
    impact: DowntimeImpact
    contracts: tuple[ContractCompliance, ...]
    parts: tuple[SparePart, ...]
    open_breakdowns: int

    @property
    def overdue_schedules(self) -> int:
        return sum(row.state.is_overdue for row in self.schedules)

    @property
    def overdue_calibrations(self) -> int:
        return sum(row.state.is_overdue for row in self.calibration)

    @property
    def low_parts(self) -> tuple[SparePart, ...]:
        return tuple(part for part in self.parts if part.stock_state is not StockState.OK)

    @property
    def needs_attention(self) -> bool:
        """Exit-1 condition: anything overdue, down, short, or breached."""
        return bool(self.overdue_schedules or self.overdue_calibrations
                    or self.open_breakdowns or self.low_parts
                    or any(not row.compliant and row.state is not ContractState.NOT_STARTED
                           for row in self.contracts))

__all__ = [
    "CALIBRATION_INTERVAL_DAYS", "CONTRACT_EXPIRING_DAYS", "DUE_SOON_DAYS", "GRACE_DAYS",
    "PREVENTIVE_INTERVAL_DAYS", "Breakdown", "BreakdownSeverity", "CalibrationStanding",
    "ContractCompliance", "ContractState", "CoverageLevel", "DowntimeImpact", "FailureMode",
    "MaintenanceCompletion", "MaintenanceSchedule", "MaintenanceSummary",
    "MaintenanceTaskKind", "Reliability", "ScheduleStanding", "ScheduleState",
    "ServiceContract", "SparePart", "SparePartUse", "StockState", "breakdowns_overlap",
    "build_schedule", "calibration_report", "contract_compliance", "downtime_impact",
    "interval_days", "overdue_fraction", "reliability", "schedule_standing",
    "schedule_state", "validate_breakdown", "validate_completion", "validate_contract",
    "validate_part_use", "validate_schedule", "validate_spare_part", "whole_minutes",
]
