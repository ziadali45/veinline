"""SLA performance assessment: one period judged exactly.

Fill and on-time rates are exact fractions over the orders placed in
the period; any late emergency order breaches on its own. Split out
of ``sla``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

from veinline.failures import reject
from veinline.orders import Urgency
from veinline.records import Reasoned
from veinline.sla_credit import credit_for
from veinline.sla_definition import (
    CreditAmount,
    SlaDefinition,
    SlaStatus,
    validate_definition,
    validate_period,
)
from veinline.timeutil import require_aware
from veinline.validation import exact_rate as _rate
from veinline.validation import require_identifier, require_int_range


@dataclass(frozen=True, kw_only=True)
class OrderCore:
    """Order identity, urgency, placement, and unit counts."""

    order_id: str
    urgency: Urgency
    placed_at: datetime
    required_units: int
    issued_units: int


def exact_minutes(delta: timedelta) -> Fraction:
    """Exact elapsed minutes, microseconds kept; negative when overdue."""
    micros = (delta.days * 86_400_000_000 + delta.seconds * 1_000_000
              + delta.microseconds)
    return Fraction(micros, 60_000_000)


@dataclass(frozen=True)
class OrderPerformance(OrderCore):
    """One order's outcome inside a measurement period.

    ``completed_at`` is when the last requested unit was issued, so
    delivery time measures the whole order, not its first unit: a
    hospital waiting on the final unit is still waiting.
    """

    completed_at: datetime | None

    @property
    def is_complete(self) -> bool:
        return self.issued_units == self.required_units

    @property
    def delivery_minutes(self) -> Fraction | None:
        """Exact elapsed minutes to completion, microseconds kept."""
        if self.completed_at is None:
            return None
        return exact_minutes(self.completed_at - self.placed_at)


def validate_order_performance(order: OrderPerformance) -> OrderPerformance:
    require_aware(order.placed_at)
    if order.completed_at is not None:
        require_aware(order.completed_at)
        if order.completed_at < order.placed_at:
            reject(f"order {order.order_id} completed before it was placed",
                   "sla_completion_before_placed")
    require_int_range(order.required_units, "required_units", minimum=1, maximum=100000)
    require_int_range(order.issued_units, "issued_units", minimum=0,
                      maximum=order.required_units)
    if order.is_complete != (order.completed_at is not None):
        reject(f"order {order.order_id} completion disagrees with issued units",
               "sla_completion_mismatch")
    return replace(order, order_id=require_identifier(order.order_id, "order_id"))


@dataclass(frozen=True, kw_only=True)
class RatePair:
    """Fill and on-time exact rates, measured or scorecarded."""

    fill_rate: Fraction | None
    on_time_rate: Fraction | None


@dataclass(frozen=True, kw_only=True)
class RateCounts(RatePair):
    """Counts and exact rates every measurement shape shares."""

    orders_count: int
    required_units: int
    issued_units: int
    on_time_orders: int
    late_orders: int
    pending_orders: int


@dataclass(frozen=True)
class BreachVerdict(Reasoned):
    """Status plus breach codes, shared by assessment and record."""

    status: SlaStatus

    @property
    def breach_codes(self) -> tuple[str, ...]:
        return self.reason_codes

    @property
    def breached(self) -> bool:
        return self.status is SlaStatus.BREACHED


_COUNT_FIELDS = ("orders_count", "required_units", "issued_units", "fill_rate",
                 "on_time_orders", "late_orders", "pending_orders", "on_time_rate")


def counts_kwargs(*values: object) -> dict[str, object]:
    """Shared counts as constructor keywords, spelled once."""
    return dict(zip(_COUNT_FIELDS, values, strict=True))


def counts_of(source: RateCounts) -> dict[str, object]:
    return counts_kwargs(source.orders_count, source.required_units,
                          source.issued_units, source.fill_rate,
                          source.on_time_orders, source.late_orders,
                          source.pending_orders, source.on_time_rate)


@dataclass(frozen=True, kw_only=True)
class DeliveryStats:
    """Per-urgency delivery timing, live assessment and stored row."""

    urgency: Urgency
    mean_delivery_minutes: Fraction | None
    worst_delivery_minutes: Fraction | None


@dataclass(frozen=True)
class UrgencyPerformance(RateCounts, DeliveryStats):
    """Exact rates for one urgency inside a measurement period."""


@dataclass(frozen=True, kw_only=True)
class PeriodOutcome(CreditAmount):
    """Identity, shortfalls, and credit a period verdict carries."""

    sla_id: str
    hospital_id: str
    period_start: date
    period_end: date
    fill_shortfall: Fraction | None
    on_time_shortfall: Fraction | None
    monthly_fee_minor: int


@dataclass(frozen=True)
class PerformanceAssessment(RateCounts, BreachVerdict, PeriodOutcome):
    """A period judged against one SLA: rates, breaches, credit."""

    by_urgency: tuple[UrgencyPerformance, ...]




def _urgency_performance(definition: SlaDefinition, urgency: Urgency,
                         orders: tuple[OrderPerformance, ...],
                         evaluated_at: datetime) -> UrgencyPerformance:
    window = definition.delivery_minutes(urgency)
    on_time = late = pending = 0
    deliveries: list[Fraction] = []
    for order in orders:
        elapsed = order.delivery_minutes
        if elapsed is not None:
            deliveries.append(elapsed)
            on_time, late = on_time + (elapsed <= window), late + (elapsed > window)
        elif definition.deadline(urgency, order.placed_at) < evaluated_at:
            late += 1
        else:
            pending += 1
    required = sum(order.required_units for order in orders)
    issued = sum(order.issued_units for order in orders)
    return UrgencyPerformance(
        urgency=urgency,
        mean_delivery_minutes=(sum(deliveries, Fraction(0)) / len(deliveries)
                               if deliveries else None),
        worst_delivery_minutes=max(deliveries) if deliveries else None,
        **counts_kwargs(len(orders), required, issued, _rate(issued, required),
                         on_time, late, pending, _rate(on_time, on_time + late)))  # type: ignore[arg-type]


def validated_orders(definition: SlaDefinition,
                      orders: tuple[OrderPerformance, ...]) -> SlaDefinition:
    """Definition checked, every order validated, duplicates refused."""
    checked = validate_definition(definition)
    seen: set[str] = set()
    for order in orders:
        validate_order_performance(order)
        if order.order_id in seen:
            reject(f"order {order.order_id} measured twice", "sla_duplicate_order")
        seen.add(order.order_id)
    return checked


def assess_performance(definition: SlaDefinition, period_start: date, period_end: date,
                       orders: tuple[OrderPerformance, ...]) -> PerformanceAssessment:
    """Judge one period's orders against the SLA, exactly.

    Fill rate is issued over requested units. On-time rate counts
    orders completed inside their urgency window over orders whose
    verdict is known: completed orders, plus unfilled orders whose
    deadline has passed by period end. An unfilled order still
    inside its window at period end is pending, neither credited
    nor blamed. Any late emergency order breaches on its own,
    however good the blended rates look.
    """
    checked = validated_orders(definition, orders)
    validate_period(checked, period_start, period_end)
    for order in orders:
        if not period_start <= order.placed_at.date() <= period_end:
            reject(f"order {order.order_id} placed outside the period",
                   "sla_order_outside_period")
    evaluated_at = datetime(period_end.year, period_end.month, period_end.day,
                            tzinfo=timezone.utc) + timedelta(days=1)
    by_urgency = tuple(_urgency_performance(
        checked, urgency, tuple(o for o in orders if o.urgency is urgency), evaluated_at)
        for urgency in Urgency)
    required = sum(part.required_units for part in by_urgency)
    issued = sum(part.issued_units for part in by_urgency)
    on_time = sum(part.on_time_orders for part in by_urgency)
    late = sum(part.late_orders for part in by_urgency)
    fill_rate, on_time_rate = _rate(issued, required), _rate(on_time, on_time + late)
    codes: list[str] = []
    if fill_rate is not None and fill_rate < checked.fill_rate_target:
        codes.append("fill_rate_breach")
    if on_time_rate is not None and on_time_rate < checked.on_time_target:
        codes.append("on_time_breach")
    emergency = next(part for part in by_urgency if part.urgency is Urgency.EMERGENCY)
    if emergency.late_orders:
        codes.append("emergency_delivery_breach")
    status = (SlaStatus.NO_ACTIVITY if not orders else
              SlaStatus.BREACHED if codes else SlaStatus.COMPLIANT)
    return PerformanceAssessment(
        status, by_urgency, reason_codes=tuple(codes),
        sla_id=checked.sla_id, hospital_id=checked.hospital_id,
        period_start=period_start, period_end=period_end,
        fill_shortfall=(max(Fraction(0), checked.fill_rate_target - fill_rate)
                        if fill_rate is not None else None),
        on_time_shortfall=(max(Fraction(0), checked.on_time_target - on_time_rate)
                           if on_time_rate is not None else None),
        credit_minor=credit_for(checked, tuple(codes)),
        monthly_fee_minor=checked.monthly_fee_minor,
        **counts_kwargs(len(orders), required, issued, fill_rate, on_time, late,
                         sum(part.pending_orders for part in by_urgency),
                         on_time_rate))  # type: ignore[arg-type]
