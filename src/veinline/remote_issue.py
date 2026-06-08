"""Remote blood fridge issue: replenishment and electronic issue.

Stock, par, temperature, wastage, and allocation live in
veinline.remote_issue_stock and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.blood import BloodGroup
from veinline.crossmatch import requires_crossmatch
from veinline.records import Reasoned
from veinline.remote_issue_stock import (
    DEFAULT_PAR,
    MAX_EXCURSION_MINUTES,
    MIN_MONITORING_COMPLETENESS,
    SAMPLE_VALIDITY_MINUTES,
    STOCKED_GROUPS,
    WASTAGE_THRESHOLD,
    AllocationLine,
    FridgeStock,
    GroupStock,
    ParAssessment,
    ParStatus,
    RemoteAllocation,
    RemoteIssue,
    TemperatureAssessment,
    WastageAssessment,
    _triggered,
    allocate_remote,
    assess_par,
    assess_temperature,
    assess_wastage,
    validate_issue,
    validate_stock,
)
from veinline.validation import (
    ParseableEnum,
)

__all__ = [
    "DEFAULT_PAR",
    "MAX_EXCURSION_MINUTES",
    "MIN_MONITORING_COMPLETENESS",
    "SAMPLE_VALIDITY_MINUTES",
    "STOCKED_GROUPS",
    "WASTAGE_THRESHOLD",
    "AllocationLine",
    "FridgeStock",
    "GroupStock",
    "ParAssessment",
    "ParStatus",
    "RemoteAllocation",
    "RemoteIssue",
    "RemoteIssueAssessment",
    "Replenishment",
    "ReplenishmentLine",
    "ReplenishmentUrgency",
    "TemperatureAssessment",
    "WastageAssessment",
    "allocate_remote",
    "assess_par",
    "assess_remote_issue",
    "assess_replenishment",
    "assess_temperature",
    "assess_wastage",
    "electronic_issue_reasons",
    "validate_issue",
    "validate_stock",
]

class ReplenishmentUrgency(ParseableEnum):
    NONE = "none"
    ROUTINE = "routine"
    URGENT = "urgent"

    @property
    def due_within_hours(self) -> int | None:
        return {ReplenishmentUrgency.NONE: None,
                ReplenishmentUrgency.ROUTINE: 24,
                ReplenishmentUrgency.URGENT: 4}[self]


@dataclass(frozen=True)
class ReplenishmentLine:
    group: BloodGroup
    remaining: int
    order_units: int


@dataclass(frozen=True)
class Replenishment(Reasoned):
    lines: tuple[ReplenishmentLine, ...]
    total_remaining: int
    total_order_units: int
    fill_rate_after: Fraction
    days_of_cover_before: Fraction
    days_of_cover_after: Fraction
    urgency: ReplenishmentUrgency


def assess_replenishment(stock: FridgeStock, allocation: RemoteAllocation,
                         temperature: TemperatureAssessment,
                         wastage: WastageAssessment) -> Replenishment:
    """What to send the fridge after this issue, and how fast.

    Order units restore each group to par from its post-issue
    remaining; a surplus group never offsets another group's
    shortfall. Urgent (4 hours) fires when O- is empty after issue,
    fill after issue is under half of par, or stock is quarantined;
    any other trigger -- below par, expiry risk (more than a quarter
    of remaining stock expiring within 48 hours), wastage above
    threshold, a monitoring gap -- is routine (24 hours).
    """
    taken = {line.group: line.units for line in allocation.lines}
    lines = tuple(ReplenishmentLine(
        group, stock.on_hand(group) - taken.get(group, 0),
        max(0, stock.par(group) - (stock.on_hand(group) - taken.get(group, 0))))
        for group in STOCKED_GROUPS)
    total_remaining = sum(line.remaining for line in lines)
    total_par = sum(stock.par(group) for group in STOCKED_GROUPS)
    fill_after = Fraction(total_remaining, total_par)
    # lines[0] is O-: STOCKED_GROUPS order is the published order.
    trigger_checks = (
        (any(line.order_units for line in lines), "below_par_after_issue"),
        (lines[0].remaining == 0, "o_neg_empty_after_issue"),
        (stock.expiring_within_48h * 4 > total_remaining > 0, "expiry_risk"),
        (temperature.quarantine, "temperature_quarantine"),
        (wastage.above_threshold, "wastage_above_threshold"),
        (temperature.monitoring_gap, "monitoring_gap"))
    reasons = _triggered(trigger_checks)
    if lines[0].remaining == 0 or fill_after < Fraction(1, 2) \
            or temperature.quarantine:
        urgency = ReplenishmentUrgency.URGENT
    elif reasons:
        urgency = ReplenishmentUrgency.ROUTINE
    else:
        urgency = ReplenishmentUrgency.NONE
    return Replenishment(
        lines, total_remaining, sum(line.order_units for line in lines), fill_after,
        Fraction(sum(stock.on_hand(g) for g in STOCKED_GROUPS),
                 stock.expected_daily_use),
        Fraction(total_remaining, stock.expected_daily_use), urgency,
        reason_codes=reasons)


def electronic_issue_reasons(stock: FridgeStock, issue: RemoteIssue,
                             temperature: TemperatureAssessment,
                             allocation: RemoteAllocation) -> tuple[str, ...]:
    """Why electronic issue from this fridge is refused, all reasons.

    Emergency override lifts only O- preservation; it never lifts a
    positive screen, a historical antibody, an unconfirmed group, an
    expired sample, quarantined stock, or an expired unit.
    """
    o_neg_held = bool(allocation.shortfall and allocation.o_neg_reserved_units
                      and issue.patient_group.rh_positive
                      and not issue.emergency_override)
    eligibility_checks = (
        (not requires_crossmatch(stock.component_type),
         "remote_component_unsupported"),
        (temperature.quarantine, "temperature_quarantine"),
        (not issue.antibody_screen_negative, "antibody_screen_not_negative"),
        (not issue.patient_group_confirmed, "patient_group_unconfirmed"),
        (issue.historical_antibody, "historical_antibody_present"),
        (issue.sample_age_minutes >= SAMPLE_VALIDITY_MINUTES, "sample_expired"),
        (issue.shortest_unit_expiry_hours <= 0, "unit_expired"),
        (bool(allocation.shortfall), "insufficient_compatible_stock"),
        (o_neg_held, "o_neg_preserved"))
    return _triggered(eligibility_checks)


@dataclass(frozen=True)
class RemoteIssueAssessment:
    stock: FridgeStock
    issue: RemoteIssue
    par: ParAssessment
    temperature: TemperatureAssessment
    wastage: WastageAssessment
    allocation: RemoteAllocation
    replenishment: Replenishment
    reason_codes: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return not self.reason_codes

    @property
    def alert(self) -> bool:
        """Exit-1 standing: ineligible, below par, excursion, quarantine."""
        return not self.eligible or self.par.below_par \
            or self.temperature.excursion or self.temperature.quarantine


def assess_remote_issue(stock: FridgeStock, issue: RemoteIssue) -> RemoteIssueAssessment:
    """Judge one issue against its frozen stock snapshot, whole."""
    temperature = assess_temperature(stock)
    wastage = assess_wastage(stock)
    allocation = allocate_remote(stock, issue)
    return RemoteIssueAssessment(
        stock, issue, assess_par(stock), temperature, wastage, allocation,
        assess_replenishment(stock, allocation, temperature, wastage),
        electronic_issue_reasons(stock, issue, temperature, allocation))
