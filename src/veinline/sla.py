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
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.orders import Urgency
from veinline.sla_assessment import (
    OrderCore,
    OrderPerformance,
    PerformanceAssessment,
    UrgencyPerformance,
    assess_performance,
    validate_order_performance,
    validated_orders,
)
from veinline.sla_credit import CreditBreakdown, CreditLine, credit_breakdown, credit_for
from veinline.sla_definition import (
    MAX_CREDIT_PERCENT,
    MAX_DELIVERY_MINUTES,
    MAX_PERIOD_DAYS,
    MIN_DELIVERY_MINUTES,
    SlaDefinition,
    SlaStatus,
    month_bounds,
    parse_month,
    period_label,
    previous_month_bounds,
    validate_definition,
    validate_period,
)
from veinline.sla_measurement import (
    SlaMeasurement,
    UrgencyMeasurement,
    measurement_from_assessment,
    urgency_measurements,
)
from veinline.sla_scorecard import (
    MonthlyScorecard,
    ScorecardEntry,
    build_scorecard,
    scorecard_entry,
)
from veinline.timeutil import require_aware
from veinline.validation import require_int_range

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
