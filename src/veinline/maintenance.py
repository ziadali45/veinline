"""Equipment maintenance management beyond the asset register.

The register (``equipment``) says when a check falls due; this area
plans the recurring work behind those dates; schedules and
calibration live in ``veinline.maintenance_schedules``, breakdowns
and reliability in ``veinline.maintenance_breakdowns``, and both
are re-exported here. Spare parts are held
against the class they fit, and service contracts are judged on
response time and preventive visits actually delivered.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from veinline import validation as v
from veinline.equipment import EquipmentKind
from veinline.failures import reject
from veinline.maintenance_breakdowns import (
    Breakdown,
    BreakdownSeverity,
    DowntimeImpact,
    FailureMode,
    Reliability,
    breakdowns_overlap,
    downtime_impact,
    reliability,
    validate_breakdown,
    whole_minutes,
)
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
