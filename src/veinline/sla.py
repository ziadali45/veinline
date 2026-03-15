"""Hospital service level agreements: targets, measurement, credits.

An SLA is the service promise attached to a hospital's billing
contract: how fast an order of each urgency must be completely
issued, what fraction of requested units must be filled, and what
fraction of orders must land inside their delivery window. Rates
are exact ``Fraction`` values and money is integer minor units, so
a breach verdict and its service credit are reproducible to the
unit and the penny -- never a float rounding away from the target.
The work lives in ``sla_definition``, ``sla_credit``,
``sla_assessment``, ``sla_measurement``, ``sla_scorecard``, and
``sla_at_risk``; this module is the public facade re-exporting them.
"""

from __future__ import annotations

from veinline.sla_assessment import (
    OrderPerformance,
    PerformanceAssessment,
    UrgencyPerformance,
    assess_performance,
    validate_order_performance,
)
from veinline.sla_at_risk import AtRiskOrder, assess_at_risk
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

