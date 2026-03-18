"""Donor retention: lifecycle, lapse risk, cohorts, reactivation.

Retention is judged as of one date from the donor's whole recorded
history up to that date. The lapse score is an exact integer sum of
four published factors (recency, frequency, deferral history, and
distance band) so staff can explain every point; cohort and return
rates are exact fractions, never floats. A donor who has not given
for five years, is permanently deferred, or is past the maximum
donation age is retired, not merely lapsed, and is never targeted.

History and vocabulary live in ``veinline.retention_history``, lapse
risk in ``veinline.retention_risk``, cohorts and targeting in
``veinline.retention_cohorts``, and persisted records in
``veinline.retention_records``; their public names are re-exported
here so existing ``veinline.retention`` callers keep working.
"""

from __future__ import annotations

from veinline.retention_cohorts import (
    CohortCurve,
    CohortPoint,
    ReturnAfterDeferral,
    cohort_curves,
    cohort_key,
    return_after_deferral,
    select_targets,
    target_refusal,
)
from veinline.retention_history import (
    ACTIVE_DAYS,
    COHORT_HORIZONS,
    CRITICAL_SCORE,
    DEFAULT_AT_RISK_SCORE,
    HIGH_SCORE,
    MAX_DONATION_AGE,
    MAX_RECORDED_COUNT,
    MIN_DONATION_AGE,
    MODERATE_SCORE,
    QUIET_DAYS,
    RETIRED_DAYS,
    CohortGrain,
    DeferralEpisode,
    DistanceBand,
    DonorHistory,
    LifecycleState,
    RiskBand,
    require_score_floor,
    require_target_limit,
    validate_history,
)
from veinline.retention_records import (
    CampaignTarget,
    DistanceProfile,
    ReactivationCampaign,
    RetentionSnapshot,
    snapshot_from,
    validate_campaign,
    validate_profile,
    validate_snapshot,
    validate_target,
)
from veinline.retention_risk import (
    LifetimeValue,
    RetentionAssessment,
    RiskFactors,
    assess_donor,
    lifecycle_state,
    lifetime_value,
    risk_factors,
)

__all__ = [
    "ACTIVE_DAYS", "COHORT_HORIZONS", "CRITICAL_SCORE", "DEFAULT_AT_RISK_SCORE",
    "HIGH_SCORE", "MAX_DONATION_AGE", "MAX_RECORDED_COUNT", "MIN_DONATION_AGE",
    "MODERATE_SCORE", "QUIET_DAYS", "RETIRED_DAYS", "CampaignTarget", "CohortCurve",
    "CohortGrain", "CohortPoint", "DeferralEpisode", "DistanceBand", "DistanceProfile",
    "DonorHistory", "LifecycleState", "LifetimeValue", "ReactivationCampaign",
    "RetentionAssessment", "RetentionSnapshot", "ReturnAfterDeferral", "RiskBand",
    "RiskFactors", "assess_donor", "cohort_curves", "cohort_key", "lifecycle_state",
    "lifetime_value", "require_score_floor", "require_target_limit",
    "return_after_deferral", "risk_factors", "select_targets", "snapshot_from",
    "target_refusal", "validate_campaign", "validate_history", "validate_profile",
    "validate_snapshot", "validate_target",
]
