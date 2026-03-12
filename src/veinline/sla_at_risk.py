"""SLA at-risk chase list: incomplete orders near their deadline.

Completed orders never appear, however late they were; this is the
list that can still be saved, plus orders already past their window
and still unfilled. Split out of ``sla``, which re-exports these.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.orders import Urgency
from veinline.sla_assessment import (
    OrderCore,
    OrderPerformance,
    exact_minutes,
    validated_orders,
)
from veinline.sla_definition import MAX_DELIVERY_MINUTES, SlaDefinition
from veinline.timeutil import require_aware
from veinline.validation import require_int_range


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
        at_risk.append(AtRiskOrder(
            deadline, exact_minutes(deadline - at), order_id=order.order_id,
            urgency=order.urgency, placed_at=order.placed_at,
            required_units=order.required_units, issued_units=order.issued_units))
    at_risk.sort(key=lambda item: (item.deadline, item.order_id))
    return tuple(at_risk)
