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

from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

from veinline.billing import percent_of, require_minor_units
from veinline.errors import VeinlineError
from veinline.failures import reject
from veinline.orders import Urgency
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range

# Delivery windows are whole minutes. The floors stop a promise no
# transport run could keep; the ceilings stop a window so wide the
# urgency label means nothing (routine caps at seven days).
MIN_DELIVERY_MINUTES = {Urgency.EMERGENCY: 15, Urgency.URGENT: 30, Urgency.ROUTINE: 60}
MAX_DELIVERY_MINUTES = {Urgency.EMERGENCY: 1440, Urgency.URGENT: 4320,
                        Urgency.ROUTINE: 10080}
MAX_CREDIT_PERCENT = 100
MAX_PERIOD_DAYS = 366


def _require_rate(value: Fraction, field: str) -> Fraction:
    """A target rate: an exact fraction in (0, 1], never a float."""
    if not isinstance(value, Fraction):
        reject(f"{field} must be an exact fraction, got {value!r}", f"invalid_{field}")
    if value <= 0 or value > 1:
        reject(f"{field} {value} outside (0, 1]", f"{field}_out_of_range")
    return value


def _require_percent(value: int, field: str) -> int:
    if type(value) is not int:
        reject(f"{field} must be a whole percent, got {value!r}", f"invalid_{field}")
    return require_int_range(value, field, minimum=0, maximum=MAX_CREDIT_PERCENT)


@dataclass(frozen=True)
class SlaDefinition(Noted):
    """One hospital's service promise under one billing contract.

    Delivery minutes are per urgency because an emergency order and
    a routine top-up are different promises; a single blended window
    would let routine speed hide emergency lateness. The monthly
    fee is the credit base: each breach kind earns its percent of
    the fee, and the cap percent bounds the month's total credit.
    """

    sla_id: str
    hospital_id: str
    contract_id: str
    effective_from: date
    effective_to: date | None
    emergency_minutes: int
    urgent_minutes: int
    routine_minutes: int
    fill_rate_target: Fraction
    on_time_target: Fraction
    monthly_fee_minor: int
    fill_credit_percent: int
    on_time_credit_percent: int
    emergency_credit_percent: int
    credit_cap_percent: int
    actor: str

    def delivery_minutes(self, urgency: Urgency) -> int:
        return {Urgency.EMERGENCY: self.emergency_minutes,
                Urgency.URGENT: self.urgent_minutes,
                Urgency.ROUTINE: self.routine_minutes}[urgency]

    def deadline(self, urgency: Urgency, placed_at: datetime) -> datetime:
        """The instant an order of ``urgency`` must be complete by."""
        require_aware(placed_at)
        return placed_at + timedelta(minutes=self.delivery_minutes(urgency))

    def covers(self, day: date) -> bool:
        return self.effective_from <= day and (
            self.effective_to is None or day <= self.effective_to)

    def covers_period(self, period_start: date, period_end: date) -> bool:
        """Whether the promise spans a whole measurement period."""
        return self.covers(period_start) and self.covers(period_end)

    def overlaps(self, start: date, end: date | None) -> bool:
        """Whether this span shares a day with ``start``..``end``."""
        starts_before_end = end is None or self.effective_from <= end
        ends_after_start = self.effective_to is None or self.effective_to >= start
        return starts_before_end and ends_after_start


def validate_definition(definition: SlaDefinition) -> SlaDefinition:
    if definition.effective_to is not None and definition.effective_to < definition.effective_from:
        reject("sla effective_to is before effective_from", "sla_end_before_start")
    windows = {urgency: definition.delivery_minutes(urgency) for urgency in Urgency}
    for urgency, minutes in windows.items():
        field = f"{urgency.value}_minutes"
        if type(minutes) is not int:
            reject(f"{field} must be whole minutes, got {minutes!r}", f"invalid_{field}")
        require_int_range(minutes, field, minimum=MIN_DELIVERY_MINUTES[urgency],
                          maximum=MAX_DELIVERY_MINUTES[urgency])
    if not (windows[Urgency.EMERGENCY] <= windows[Urgency.URGENT]
            <= windows[Urgency.ROUTINE]):
        reject("delivery windows must not shrink as urgency falls",
               "sla_windows_out_of_order")
    return replace(
        definition, sla_id=require_identifier(definition.sla_id, "sla_id"),
        hospital_id=require_identifier(definition.hospital_id, "hospital_id"),
        contract_id=require_identifier(definition.contract_id, "contract_id"),
        fill_rate_target=_require_rate(definition.fill_rate_target, "fill_rate_target"),
        on_time_target=_require_rate(definition.on_time_target, "on_time_target"),
        monthly_fee_minor=require_minor_units(definition.monthly_fee_minor,
                                              "monthly_fee_minor"),
        fill_credit_percent=_require_percent(definition.fill_credit_percent,
                                             "fill_credit_percent"),
        on_time_credit_percent=_require_percent(definition.on_time_credit_percent,
                                                "on_time_credit_percent"),
        emergency_credit_percent=_require_percent(definition.emergency_credit_percent,
                                                  "emergency_credit_percent"),
        credit_cap_percent=_require_percent(definition.credit_cap_percent,
                                            "credit_cap_percent"),
        actor=definition.actor.strip(), notes=definition.notes.strip())


class SlaStatus(ParseableEnum):
    COMPLIANT = "compliant"
    BREACHED = "breached"
    NO_ACTIVITY = "no_activity"


def month_bounds(year: int, month: int) -> tuple[date, date]:
    """First and last calendar day of a month, leap years included."""
    require_int_range(year, "year", minimum=2000, maximum=2100)
    require_int_range(month, "month", minimum=1, maximum=12)
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def parse_month(text: str) -> tuple[date, date]:
    """``YYYY-MM`` as its month bounds; anything else is refused."""
    year_text, dash, month_text = text.strip().partition("-")
    if not dash or not (year_text.isdigit() and month_text.isdigit()):
        reject(f"month {text!r} is not spelled YYYY-MM", "bad_month")
    try:
        return month_bounds(int(year_text), int(month_text))
    except (ValueError, VeinlineError):
        reject(f"month {text!r} is not spelled YYYY-MM", "bad_month")


def validate_period(definition: SlaDefinition, period_start: date,
                    period_end: date) -> None:
    """A measurement period: ordered, bounded, inside the promise."""
    if period_end < period_start:
        reject("measurement period_end is before period_start", "sla_period_inverted")
    if (period_end - period_start).days + 1 > MAX_PERIOD_DAYS:
        reject(f"measurement period exceeds {MAX_PERIOD_DAYS} days", "sla_period_too_long")
    if not definition.covers_period(period_start, period_end):
        reject(f"sla {definition.sla_id} does not cover "
               f"{period_start.isoformat()}..{period_end.isoformat()}",
               "sla_period_outside_definition")


def credit_for(definition: SlaDefinition, breach_codes: tuple[str, ...]) -> int:
    """Service credit in exact minor units for a set of breaches.

    Each breach kind earns its percent of the monthly fee (round
    half up once per kind, the billing area's one rounding rule);
    the cap percent of the fee bounds the total, so a catastrophic
    month cannot credit more than the contract agreed.
    """
    percents = {"fill_rate_breach": definition.fill_credit_percent,
                "on_time_breach": definition.on_time_credit_percent,
                "emergency_delivery_breach": definition.emergency_credit_percent}
    earned = sum(percent_of(definition.monthly_fee_minor, percents[code])
                 for code in breach_codes if code in percents)
    cap = percent_of(definition.monthly_fee_minor, definition.credit_cap_percent)
    return min(earned, cap)


@dataclass(frozen=True)
class OrderPerformance:
    """One order's outcome inside a measurement period.

    ``completed_at`` is when the last requested unit was issued, so
    delivery time measures the whole order, not its first unit: a
    hospital waiting on the final unit is still waiting.
    """

    order_id: str
    urgency: Urgency
    placed_at: datetime
    required_units: int
    issued_units: int
    completed_at: datetime | None

    @property
    def complete(self) -> bool:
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
    if order.complete != (order.completed_at is not None):
        reject(f"order {order.order_id} completion disagrees with issued units",
               "sla_completion_mismatch")
    return replace(order, order_id=require_identifier(order.order_id, "order_id"))


@dataclass(frozen=True)
class UrgencyPerformance:
    """Exact rates for one urgency inside a measurement period."""

    urgency: Urgency
    orders_count: int
    required_units: int
    issued_units: int
    fill_rate: Fraction | None
    on_time_orders: int
    late_orders: int
    pending_orders: int
    on_time_rate: Fraction | None
    mean_delivery_minutes: Fraction | None
    worst_delivery_minutes: Fraction | None


@dataclass(frozen=True)
class PerformanceAssessment(Reasoned):
    """A period judged against one SLA: rates, breaches, credit."""

    sla_id: str
    hospital_id: str
    period_start: date
    period_end: date
    status: SlaStatus
    orders_count: int
    required_units: int
    issued_units: int
    fill_rate: Fraction | None
    on_time_orders: int
    late_orders: int
    pending_orders: int
    on_time_rate: Fraction | None
    fill_shortfall: Fraction | None
    on_time_shortfall: Fraction | None
    credit_minor: int
    monthly_fee_minor: int
    by_urgency: tuple[UrgencyPerformance, ...]

    @property
    def breach_codes(self) -> tuple[str, ...]:
        return self.reason_codes

    @property
    def breached(self) -> bool:
        return self.status is SlaStatus.BREACHED


def _rate(numerator: int, denominator: int) -> Fraction | None:
    return Fraction(numerator, denominator) if denominator else None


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
        urgency, len(orders), required, issued, _rate(issued, required), on_time,
        late, pending, _rate(on_time, on_time + late),
        sum(deliveries, Fraction(0)) / len(deliveries) if deliveries else None,
        max(deliveries) if deliveries else None)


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
    checked = validate_definition(definition)
    validate_period(checked, period_start, period_end)
    seen: set[str] = set()
    for order in orders:
        validate_order_performance(order)
        if order.order_id in seen:
            reject(f"order {order.order_id} measured twice", "sla_duplicate_order")
        seen.add(order.order_id)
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
        checked.sla_id, checked.hospital_id, period_start, period_end, status,
        len(orders), required, issued, fill_rate, on_time, late,
        sum(part.pending_orders for part in by_urgency), on_time_rate,
        max(Fraction(0), checked.fill_rate_target - fill_rate)
        if fill_rate is not None else None,
        max(Fraction(0), checked.on_time_target - on_time_rate)
        if on_time_rate is not None else None,
        credit_for(checked, tuple(codes)), checked.monthly_fee_minor, by_urgency,
        reason_codes=tuple(codes))
