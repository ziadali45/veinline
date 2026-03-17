"""Cohort retention curves and reactivation targeting.

Exact retention rates by first-donation cohort, return-after-deferral
rates, and the ranked selection of lapsed donors a reactivation
campaign may target (consent and safety refusals first). Split from
``veinline.retention``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.failures import reject
from veinline.forecasting import median_fraction
from veinline.retention_history import (
    COHORT_HORIZONS,
    DEFAULT_AT_RISK_SCORE,
    MAX_DONATION_AGE,
    MIN_DONATION_AGE,
    CohortGrain,
    DonorHistory,
    LifecycleState,
    _exact_rate,
    require_score_floor,
    require_target_limit,
    validate_history,
)
from veinline.retention_risk import RetentionAssessment, assess_donor


@dataclass(frozen=True)
class CohortPoint:
    """Retention at one horizon: exact rate over mature donors only."""

    horizon_days: int
    eligible_donors: int
    retained_donors: int

    @property
    def rate(self) -> Fraction | None:
        return _exact_rate(self.retained_donors, self.eligible_donors)


@dataclass(frozen=True)
class CohortCurve:
    """Donors grouped by first donation, and how many came back."""

    cohort: str
    grain: CohortGrain
    donors: int
    repeat_donors: int
    total_donations: int
    total_components: int
    points: tuple[CohortPoint, ...]

    @property
    def repeat_rate(self) -> Fraction:
        return Fraction(self.repeat_donors, self.donors)

    @property
    def mean_donations(self) -> Fraction:
        return Fraction(self.total_donations, self.donors)

    @property
    def mean_components(self) -> Fraction:
        return Fraction(self.total_components, self.donors)


def _validated(histories: tuple[DonorHistory, ...],
               as_of: date) -> tuple[DonorHistory, ...]:
    return tuple(validate_history(item, as_of=as_of) for item in histories)


def cohort_key(first_on: date, grain: CohortGrain) -> str:
    if grain is CohortGrain.YEAR:
        return f"{first_on.year:04d}"
    return f"{first_on.year:04d}-Q{(first_on.month - 1) // 3 + 1}"


def _retained_within(history: DonorHistory, horizon_days: int) -> bool:
    """A further donation after the first, inside the horizon."""
    first = history.donation_dates[0]
    return any(first < given and (given - first).days <= horizon_days
               for given in history.donation_dates[1:])


def cohort_curves(histories: tuple[DonorHistory, ...], *, as_of: date,
                  grain: CohortGrain = CohortGrain.QUARTER) -> tuple[CohortCurve, ...]:
    """Exact retention curves by first-donation year or quarter.

    A donor enters a horizon's denominator only once that horizon
    has fully elapsed since their first donation, so a young cohort
    is never marked down for time it has not had. Never-donated
    donors belong to no cohort.
    """
    grouped: dict[str, list[DonorHistory]] = {}
    for checked in _validated(histories, as_of):
        if checked.first_donation_on is not None:
            grouped.setdefault(cohort_key(checked.first_donation_on, grain),
                               []).append(checked)
    curves = []
    for key in sorted(grouped):
        members = grouped[key]
        points = []
        for horizon in COHORT_HORIZONS:
            mature = [member for member in members
                      if member.first_donation_on is not None
                      and (as_of - member.first_donation_on).days >= horizon]
            retained = sum(_retained_within(member, horizon) for member in mature)
            points.append(CohortPoint(horizon, len(mature), retained))
        curves.append(CohortCurve(
            key, grain, len(members),
            sum(member.donation_count > 1 for member in members),
            sum(member.donation_count for member in members),
            sum(member.component_count for member in members), tuple(points)))
    return tuple(curves)


@dataclass(frozen=True)
class ReturnAfterDeferral:
    """Exact return rate over deferrals that have already ended."""

    ended_deferrals: int
    returned: int
    median_days_to_return: Fraction | None

    @property
    def rate(self) -> Fraction | None:
        return _exact_rate(self.returned, self.ended_deferrals)


def return_after_deferral(histories: tuple[DonorHistory, ...], *,
                          as_of: date) -> ReturnAfterDeferral:
    """How many ended temporary deferrals were followed by a donation."""
    ended = 0
    waits: list[int] = []
    for checked in _validated(histories, as_of):
        for episode in checked.deferral_episodes:
            if episode.ended_on is None or episode.ended_on > as_of:
                continue
            ended += 1
            if episode.returned_on is not None:
                waits.append((episode.returned_on - episode.ended_on).days)
    return ReturnAfterDeferral(ended, len(waits), median_fraction(waits))


def target_refusal(history: DonorHistory, assessment: RetentionAssessment, *,
                   min_score: int = DEFAULT_AT_RISK_SCORE) -> str | None:
    """Why this donor must not be targeted for reactivation, if any.

    Consent and safety first (opt-out, deferral, age), then the
    lifecycle rule: only lapsed donors at or above the score floor
    are reactivation targets. Retired donors are never chased.
    """
    require_score_floor(min_score)
    if history.donor_id.strip() != assessment.donor_id:
        reject("assessment belongs to a different donor", "assessment_donor_mismatch")
    age = history.age_on(assessment.as_of)
    checks = (
        (history.opted_out, "donor_opted_out"),
        (history.permanently_deferred, "permanently_deferred"),
        (history.deferred_until is not None
         and assessment.as_of < history.deferred_until, "temporarily_deferred"),
        (age < MIN_DONATION_AGE, "under_minimum_age"),
        (age > MAX_DONATION_AGE or assessment.state is LifecycleState.RETIRED, "retired"),
        (assessment.state is not LifecycleState.LAPSED, "not_lapsed"),
        (assessment.risk_score < min_score, "below_risk_threshold"),
    )
    return next((code for refused, code in checks if refused), None)


def select_targets(histories: tuple[DonorHistory, ...], *, as_of: date,
                   min_score: int = DEFAULT_AT_RISK_SCORE,
                   limit: int = 100) -> tuple[RetentionAssessment, ...]:
    """Ranked reactivation targets: score, then longest quiet, then id."""
    require_target_limit(limit)
    judged = [(history, assess_donor(history, as_of=as_of)) for history in histories]
    ranked = [assessment for history, assessment in judged
              if target_refusal(history, assessment, min_score=min_score) is None]
    ranked.sort(key=lambda item: (-item.risk_score, -(item.recency_days or 0),
                                  item.donor_id))
    return tuple(ranked[:limit])

