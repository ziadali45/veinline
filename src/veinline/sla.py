"""Hospital service level agreements: targets, measurement, credits.

An SLA is the service promise attached to a hospital's billing
contract: how fast an order of each urgency must be completely
issued, what fraction of requested units must be filled, and what
fraction of orders must land inside their delivery window. Rates
are exact ``Fraction`` values and money is integer minor units, so
a breach verdict and its service credit are reproducible to the
unit and the penny -- never a float rounding away from the target.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.failures import reject
from veinline.orders import Urgency
from veinline.records import Noted, Reasoned
from veinline.sla_assessment import (
    BreachVerdict,
    DeliveryStats,
    OrderCore,
    OrderPerformance,
    PerformanceAssessment,
    PeriodOutcome,
    RateCounts,
    RatePair,
    UrgencyPerformance,
    assess_performance,
    counts_of,
    validate_order_performance,
    validated_orders,
)
from veinline.sla_credit import CreditBreakdown, CreditLine, credit_breakdown, credit_for
from veinline.sla_definition import (
    MAX_CREDIT_PERCENT,
    MAX_DELIVERY_MINUTES,
    MAX_PERIOD_DAYS,
    MIN_DELIVERY_MINUTES,
    CreditAmount,
    HospitalContractRef,
    SlaDefinition,
    SlaStatus,
    SlaTargets,
    month_bounds,
    parse_month,
    period_label,
    previous_month_bounds,
    validate_definition,
    validate_period,
)
from veinline.timeutil import require_aware
from veinline.validation import require_identifier, require_int_range

__all__ = [
    "MAX_CREDIT_PERCENT", "MAX_DELIVERY_MINUTES", "MAX_PERIOD_DAYS",
    "MIN_DELIVERY_MINUTES", "AtRiskOrder", "CreditBreakdown", "CreditLine",
    "MonthlyScorecard", "OrderPerformance", "PerformanceAssessment",
    "ScorecardEntry", "SlaDefinition", "SlaMeasurement", "SlaStatus",
    "UrgencyMeasurement", "UrgencyPerformance", "assess_at_risk",
    "assess_performance", "build_scorecard", "credit_breakdown", "credit_for",
    "measurement_from_assessment", "month_bounds", "parse_month", "period_label",
    "previous_month_bounds", "scorecard_entry", "urgency_measurements",
    "validate_definition", "validate_order_performance", "validate_period",
]

@dataclass(frozen=True, kw_only=True)
class _MeasurementRef:
    """Stored measurement identifier a record or urgency row names."""

    measurement_id: str


@dataclass(frozen=True)
class SlaMeasurement(RateCounts, BreachVerdict, Noted, PeriodOutcome,
                     _MeasurementRef):
    """A stored period verdict: the assessment, snapshotted whole.

    Rates and shortfalls are stored as exact fraction text, so the
    scorecard a hospital disputes next quarter reads back the same
    numbers the credit was computed from.
    """

    measured_at: datetime
    actor: str


@dataclass(frozen=True)
class UrgencyMeasurement(RateCounts, DeliveryStats, _MeasurementRef):
    """One urgency row of a stored measurement."""


def measurement_from_assessment(measurement_id: str, assessment: PerformanceAssessment,
                                measured_at: datetime, *, actor: str,
                                notes: str = "") -> SlaMeasurement:
    require_aware(measured_at)
    return SlaMeasurement(
        assessment.status, measured_at, actor.strip(), notes=notes.strip(),
        measurement_id=require_identifier(measurement_id, "measurement_id"),
        reason_codes=assessment.reason_codes, sla_id=assessment.sla_id,
        hospital_id=assessment.hospital_id, period_start=assessment.period_start,
        period_end=assessment.period_end, fill_shortfall=assessment.fill_shortfall,
        on_time_shortfall=assessment.on_time_shortfall,
        credit_minor=assessment.credit_minor,
        monthly_fee_minor=assessment.monthly_fee_minor,
        **counts_of(assessment))  # type: ignore[arg-type]


def urgency_measurements(measurement_id: str,
                         assessment: PerformanceAssessment) -> tuple[UrgencyMeasurement, ...]:
    return tuple(UrgencyMeasurement(
        measurement_id=measurement_id, urgency=part.urgency,
        mean_delivery_minutes=part.mean_delivery_minutes,
        worst_delivery_minutes=part.worst_delivery_minutes,
        **counts_of(part))  # type: ignore[arg-type]
        for part in assessment.by_urgency)


@dataclass(frozen=True, kw_only=True)
class _MonthScope:
    """Hospital and month bounds a scorecard and its entries share."""

    hospital_id: str
    month_start: date
    month_end: date


@dataclass(frozen=True)
class ScorecardEntry(Reasoned, _MonthScope, SlaTargets, RatePair, HospitalContractRef,
                     CreditAmount):
    """One SLA's standing for one month; unmeasured is its own flag."""

    sla_id: str
    measured: bool
    measurement_id: str | None
    status: SlaStatus | None


@dataclass(frozen=True)
class MonthlyScorecard(_MonthScope):
    """Every SLA a hospital held in a month, judged together."""

    entries: tuple[ScorecardEntry, ...]
    measured_count: int
    compliant_count: int
    breached_count: int
    missing_count: int
    total_credit_minor: int
    previous_credit_minor: int | None = None

    @property
    def credit_delta_minor(self) -> int | None:
        """Credit change vs last month; None without a comparable base."""
        if self.previous_credit_minor is None:
            return None
        return self.total_credit_minor - self.previous_credit_minor

    @property
    def needs_attention(self) -> bool:
        return any(not entry.measured or entry.status is not SlaStatus.COMPLIANT
                   for entry in self.entries)


def scorecard_entry(definition: SlaDefinition, month_start: date, month_end: date,
                    measurement: SlaMeasurement | None) -> ScorecardEntry:
    """Pair a definition with its month measurement, or its absence."""
    if measurement is not None and (
            measurement.sla_id != definition.sla_id
            or not month_start <= measurement.period_start
            or not measurement.period_end <= month_end):
        reject(f"measurement {measurement.measurement_id} is not "
               f"{definition.sla_id} for {month_start.isoformat()}",
               "sla_scorecard_mismatch")
    codes = measurement.reason_codes if measurement else ("measurement_missing",)
    return ScorecardEntry(
        definition.sla_id, measurement is not None,
        measurement.measurement_id if measurement else None,
        measurement.status if measurement else None, reason_codes=codes,
        contract_id=definition.contract_id,
        credit_minor=measurement.credit_minor if measurement else 0,
        fill_rate=measurement.fill_rate if measurement else None,
        on_time_rate=measurement.on_time_rate if measurement else None,
        hospital_id=definition.hospital_id, month_start=month_start,
        month_end=month_end, fill_rate_target=definition.fill_rate_target,
        on_time_target=definition.on_time_target)


def build_scorecard(hospital_id: str, month_start: date, month_end: date,
                    entries: tuple[ScorecardEntry, ...], *,
                    previous_credit_minor: int | None = None) -> MonthlyScorecard:
    return MonthlyScorecard(
        entries,
        sum(1 for entry in entries if entry.measured),
        sum(1 for entry in entries if entry.status is SlaStatus.COMPLIANT),
        sum(1 for entry in entries if entry.status is SlaStatus.BREACHED),
        sum(1 for entry in entries if not entry.measured),
        sum(entry.credit_minor for entry in entries),
        previous_credit_minor=previous_credit_minor, hospital_id=hospital_id,
        month_start=month_start, month_end=month_end)


@dataclass(frozen=True)
class AtRiskOrder(OrderCore):
    """An incomplete order whose SLA deadline is near or passed."""

    deadline: datetime
    minutes_to_deadline: Fraction

    @property
    def remaining_units(self) -> int:
        return self.required_units - self.issued_units

    @property
    def overdue(self) -> bool:
        return self.minutes_to_deadline < 0


def assess_at_risk(definition: SlaDefinition,
                   orders: tuple[OrderPerformance, ...], at: datetime, *,
                   within_minutes: int) -> tuple[AtRiskOrder, ...]:
    """Incomplete orders due within the horizon, soonest first.

    Completed orders never appear, however late they were: this is
    the chase list for orders that can still be saved, plus those
    already past their window and still unfilled. Minutes to the
    deadline are exact and negative once overdue.
    """
    checked = validated_orders(definition, orders)
    require_aware(at)
    require_int_range(within_minutes, "within_minutes", minimum=0,
                      maximum=MAX_DELIVERY_MINUTES[Urgency.ROUTINE])
    horizon = at + timedelta(minutes=within_minutes)
    at_risk: list[AtRiskOrder] = []
    for order in orders:
        if order.is_complete or order.placed_at > at:
            continue
        deadline = checked.deadline(order.urgency, order.placed_at)
        if deadline > horizon:
            continue
        remaining = deadline - at
        micros = (remaining.days * 86_400_000_000
                  + remaining.seconds * 1_000_000 + remaining.microseconds)
        at_risk.append(AtRiskOrder(
            deadline, Fraction(micros, 60_000_000), order_id=order.order_id,
            urgency=order.urgency, placed_at=order.placed_at,
            required_units=order.required_units, issued_units=order.issued_units))
    at_risk.sort(key=lambda item: (item.deadline, item.order_id))
    return tuple(at_risk)
