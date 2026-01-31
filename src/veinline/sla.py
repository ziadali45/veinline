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


@dataclass(frozen=True, kw_only=True)
class _Targets:
    """Exact rate targets a definition promises and a scorecard judges."""

    fill_rate_target: Fraction
    on_time_target: Fraction


@dataclass(frozen=True, kw_only=True)
class _HospitalContract:
    """Hospital and billing contract an agreement or entry names."""

    hospital_id: str
    contract_id: str


@dataclass(frozen=True, kw_only=True)
class _CreditAmount:
    """Service credit in exact minor units."""

    credit_minor: int


@dataclass(frozen=True)
class SlaDefinition(Noted, _Targets, _HospitalContract):
    """One hospital's service promise under one billing contract.

    Delivery minutes are per urgency because an emergency order and
    a routine top-up are different promises; a single blended window
    would let routine speed hide emergency lateness. The monthly
    fee is the credit base: each breach kind earns its percent of
    the fee, and the cap percent bounds the month's total credit.
    """

    sla_id: str
    effective_from: date
    effective_to: date | None
    emergency_minutes: int
    urgent_minutes: int
    routine_minutes: int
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
    percents = {field: _require_percent(getattr(definition, field), field)
                for field in ("fill_credit_percent", "on_time_credit_percent",
                              "emergency_credit_percent", "credit_cap_percent")}
    return replace(
        definition, sla_id=require_identifier(definition.sla_id, "sla_id"),
        hospital_id=require_identifier(definition.hospital_id, "hospital_id"),
        contract_id=require_identifier(definition.contract_id, "contract_id"),
        fill_rate_target=_require_rate(definition.fill_rate_target, "fill_rate_target"),
        on_time_target=_require_rate(definition.on_time_target, "on_time_target"),
        monthly_fee_minor=require_minor_units(definition.monthly_fee_minor,
                                              "monthly_fee_minor"),
        actor=definition.actor.strip(), notes=definition.notes.strip(),
        **percents)  # type: ignore[arg-type]


class SlaStatus(ParseableEnum):
    COMPLIANT = "compliant"
    BREACHED = "breached"
    NO_ACTIVITY = "no_activity"


def month_bounds(year: int, month: int) -> tuple[date, date]:
    """First and last calendar day of a month, leap years included."""
    require_int_range(year, "year", minimum=2000, maximum=2100)
    require_int_range(month, "month", minimum=1, maximum=12)
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def previous_month_bounds(month_start: date) -> tuple[date, date]:
    """Bounds of the month before ``month_start``'s month."""
    last_day_before = month_start - timedelta(days=1)
    return month_bounds(last_day_before.year, last_day_before.month)


def parse_month(text: str) -> tuple[date, date]:
    """``YYYY-MM`` as its month bounds; anything else is refused."""
    year_text, dash, month_text = text.strip().partition("-")
    if dash and year_text.isdigit() and month_text.isdigit():
        try:
            return month_bounds(int(year_text), int(month_text))
        except VeinlineError:
            pass
    return reject(f"month {text!r} is not spelled YYYY-MM", "bad_month")


def period_label(period_start: date, period_end: date) -> str:
    """``YYYY-MM-DD..YYYY-MM-DD`` for messages and audit details."""
    return f"{period_start.isoformat()}..{period_end.isoformat()}"


def validate_period(definition: SlaDefinition, period_start: date,
                    period_end: date) -> None:
    """A measurement period: ordered, bounded, inside the promise."""
    if period_end < period_start:
        reject("measurement period_end is before period_start", "sla_period_inverted")
    if (period_end - period_start).days + 1 > MAX_PERIOD_DAYS:
        reject(f"measurement period exceeds {MAX_PERIOD_DAYS} days", "sla_period_too_long")
    if not definition.covers_period(period_start, period_end):
        reject(f"sla {definition.sla_id} does not cover "
               f"{period_label(period_start, period_end)}",
               "sla_period_outside_definition")


@dataclass(frozen=True)
class CreditLine:
    """One breach kind's earned credit before the cap applies."""

    breach_code: str
    percent: int
    amount_minor: int


@dataclass(frozen=True)
class CreditBreakdown(_CreditAmount):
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
class _PeriodOutcome(_CreditAmount):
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
class ScorecardEntry(Reasoned, _MonthScope, _Targets, _RatePair, _HospitalContract,
                     _CreditAmount):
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
