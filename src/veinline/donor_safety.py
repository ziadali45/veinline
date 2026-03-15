"""Donor adverse-event surveillance: the haemovigilance return.

Distinct from the bedside donor-reaction log (``reactions``) and from
recipient workups: this area records harm to the donor. The taxonomy
and grading rules live in ``veinline.donor_safety_taxonomy``, events
and their follow-up chase in ``veinline.donor_safety_events``, and
exact rates and trends in ``veinline.donor_safety_rates``; their
public names are re-exported here so existing
``veinline.donor_safety`` callers keep working.
"""

from __future__ import annotations

from veinline.donor_safety_events import (
    DonorSafetyEvent,
    DonorSafetyFollowUp,
    FollowUpMethod,
    FollowUpOutcome,
    FollowUpState,
    follow_up_state,
    validate_event,
    validate_follow_up,
)
from veinline.donor_safety_rates import (
    SIGNAL_MIN_EVENTS,
    SIGNAL_RATIO,
    TREND_RELATIVE_SLOPE,
    FollowUpCompletion,
    PeriodComparison,
    PeriodRate,
    RateCell,
    RiskFactorCell,
    TrendAssessment,
    alert_types,
    assess_trend,
    compare_periods,
    follow_up_completion,
    period_rate,
    rate_cells,
    rate_per_10000,
    rates_by_experience,
    rates_by_site,
    rates_by_type,
    risk_factor_cells,
)
from veinline.donor_safety_taxonomy import (
    EVENT_DEFINITIONS,
    EVIDENCE_CODES,
    RISK_FACTOR_TYPES,
    RISK_FACTORS,
    DonorEventAssessment,
    DonorEventType,
    DonorExperience,
    DonorSeverityGrade,
    EventDefinition,
    assess_event,
    definition_for,
    follow_up_due_at,
    normalise_evidence,
    normalise_risk_factors,
)

__all__ = [
    "EVENT_DEFINITIONS", "EVIDENCE_CODES", "RISK_FACTORS", "RISK_FACTOR_TYPES",
    "SIGNAL_MIN_EVENTS", "SIGNAL_RATIO", "TREND_RELATIVE_SLOPE", "DonorEventAssessment",
    "DonorEventType", "DonorExperience", "DonorSafetyEvent", "DonorSafetyFollowUp",
    "DonorSeverityGrade", "EventDefinition", "FollowUpCompletion", "FollowUpMethod",
    "FollowUpOutcome", "FollowUpState", "PeriodComparison", "PeriodRate", "RateCell",
    "RiskFactorCell", "TrendAssessment", "alert_types", "assess_event", "assess_trend",
    "compare_periods", "definition_for", "follow_up_completion", "follow_up_due_at",
    "follow_up_state", "normalise_evidence", "normalise_risk_factors", "period_rate",
    "rate_cells", "rate_per_10000", "rates_by_experience", "rates_by_site", "rates_by_type",
    "risk_factor_cells", "validate_event", "validate_follow_up",
]
