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

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

from veinline.billing import percent_of
from veinline.failures import reject
from veinline.orders import Urgency
from veinline.records import Noted, Reasoned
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
from veinline.validation import exact_rate as _rate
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

@dataclass(frozen=True)
class CreditLine:
    """One breach kind's earned credit before the cap applies."""

    breach_code: str
    percent: int
    amount_minor: int


@dataclass(frozen=True)
class CreditBreakdown(CreditAmount):
    """How a month's service credit was earned and bounded."""

    lines: tuple[CreditLine, ...]
    earned_minor: int
    cap_minor: int

    @property
    def capped(self) -> bool:
        return self.earned_minor > self.cap_minor


def credit_breakdown(definition: SlaDefinition,
                     breach_codes: tuple[str, ...]) -> CreditBreakdown:
    """Itemised service credit in exact minor units per breach kind.

    Each breach kind earns its percent of the monthly fee (round
    half up once per kind, the billing area's one rounding rule);
    the cap percent of the fee bounds the total, so a catastrophic
    month cannot credit more than the contract agreed. The lines
    stay itemised so a hospital can see which promise cost what,
    even when the cap then trims the total.
    """
    percents = {"fill_rate_breach": definition.fill_credit_percent,
                "on_time_breach": definition.on_time_credit_percent,
                "emergency_delivery_breach": definition.emergency_credit_percent}
    lines = tuple(CreditLine(code, percents[code],
                             percent_of(definition.monthly_fee_minor, percents[code]))
                  for code in breach_codes if code in percents)
    earned = sum(line.amount_minor for line in lines)
    cap = percent_of(definition.monthly_fee_minor, definition.credit_cap_percent)
    return CreditBreakdown(lines, earned, cap, credit_minor=min(earned, cap))


def credit_for(definition: SlaDefinition, breach_codes: tuple[str, ...]) -> int:
    """Total service credit; see ``credit_breakdown`` for the lines."""
    return credit_breakdown(definition, breach_codes).credit_minor


@dataclass(frozen=True, kw_only=True)
class _OrderCore:
    """Order identity, urgency, placement, and unit counts."""

    order_id: str
    urgency: Urgency
    placed_at: datetime
    required_units: int
    issued_units: int


@dataclass(frozen=True)
class OrderPerformance(_OrderCore):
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
        elapsed = self.completed_at - self.placed_at
        micros = elapsed.days * 86_400_000_000 + elapsed.seconds * 1_000_000
        return Fraction(micros + elapsed.microseconds, 60_000_000)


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
class _RatePair:
    """Fill and on-time exact rates, measured or scorecarded."""

    fill_rate: Fraction | None
    on_time_rate: Fraction | None


@dataclass(frozen=True, kw_only=True)
class _RateCounts(_RatePair):
    """Counts and exact rates every measurement shape shares."""

    orders_count: int
    required_units: int
    issued_units: int
    on_time_orders: int
    late_orders: int
    pending_orders: int


@dataclass(frozen=True)
class _BreachVerdict(Reasoned):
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


def _counts_kwargs(*values: object) -> dict[str, object]:
    """Shared counts as constructor keywords, spelled once."""
    return dict(zip(_COUNT_FIELDS, values, strict=True))


def _counts_of(source: _RateCounts) -> dict[str, object]:
    return _counts_kwargs(source.orders_count, source.required_units,
                          source.issued_units, source.fill_rate,
                          source.on_time_orders, source.late_orders,
                          source.pending_orders, source.on_time_rate)


@dataclass(frozen=True, kw_only=True)
class _DeliveryStats:
    """Per-urgency delivery timing, live assessment and stored row."""

    urgency: Urgency
    mean_delivery_minutes: Fraction | None
    worst_delivery_minutes: Fraction | None


@dataclass(frozen=True)
class UrgencyPerformance(_RateCounts, _DeliveryStats):
    """Exact rates for one urgency inside a measurement period."""


@dataclass(frozen=True, kw_only=True)
class _PeriodOutcome(CreditAmount):
    """Identity, shortfalls, and credit a period verdict carries."""

    sla_id: str
    hospital_id: str
    period_start: date
    period_end: date
    fill_shortfall: Fraction | None
    on_time_shortfall: Fraction | None
    monthly_fee_minor: int


@dataclass(frozen=True)
class PerformanceAssessment(_RateCounts, _BreachVerdict, _PeriodOutcome):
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
        **_counts_kwargs(len(orders), required, issued, _rate(issued, required),
                         on_time, late, pending, _rate(on_time, on_time + late)))  # type: ignore[arg-type]


def _validated_orders(definition: SlaDefinition,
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
    checked = _validated_orders(definition, orders)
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
        **_counts_kwargs(len(orders), required, issued, fill_rate, on_time, late,
                         sum(part.pending_orders for part in by_urgency),
                         on_time_rate))  # type: ignore[arg-type]


@dataclass(frozen=True, kw_only=True)
class _MeasurementRef:
    """Stored measurement identifier a record or urgency row names."""

    measurement_id: str


@dataclass(frozen=True)
class SlaMeasurement(_RateCounts, _BreachVerdict, Noted, _PeriodOutcome,
                     _MeasurementRef):
    """A stored period verdict: the assessment, snapshotted whole.

    Rates and shortfalls are stored as exact fraction text, so the
    scorecard a hospital disputes next quarter reads back the same
    numbers the credit was computed from.
    """

    measured_at: datetime
    actor: str


@dataclass(frozen=True)
class UrgencyMeasurement(_RateCounts, _DeliveryStats, _MeasurementRef):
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
        **_counts_of(assessment))  # type: ignore[arg-type]


def urgency_measurements(measurement_id: str,
                         assessment: PerformanceAssessment) -> tuple[UrgencyMeasurement, ...]:
    return tuple(UrgencyMeasurement(
        measurement_id=measurement_id, urgency=part.urgency,
        mean_delivery_minutes=part.mean_delivery_minutes,
        worst_delivery_minutes=part.worst_delivery_minutes,
        **_counts_of(part))  # type: ignore[arg-type]
        for part in assessment.by_urgency)


@dataclass(frozen=True, kw_only=True)
class _MonthScope:
    """Hospital and month bounds a scorecard and its entries share."""

    hospital_id: str
    month_start: date
    month_end: date


@dataclass(frozen=True)
class ScorecardEntry(Reasoned, _MonthScope, SlaTargets, _RatePair, HospitalContractRef,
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
class AtRiskOrder(_OrderCore):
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
    checked = _validated_orders(definition, orders)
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
