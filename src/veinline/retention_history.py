"""Donor history and retention vocabulary: states, bands, episodes.

The shared foundation for retention judging: lifecycle and distance
bands, the risk-band thresholds, one donor's recorded history with
its deferral episodes, and the validation that history must pass
before any score, cohort, or campaign reads it. Split from
``veinline.retention``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from veinline.failures import reject
from veinline.timeutil import age_on
from veinline.validation import (
    ParseableEnum,
    require_identifier,
    require_int_range,
)

ACTIVE_DAYS = 365
RETIRED_DAYS = 1825
MAX_DONATION_AGE = 65
MIN_DONATION_AGE = 18
DEFAULT_AT_RISK_SCORE = 50
COHORT_HORIZONS = (182, 365, 730, 1095)
MAX_RECORDED_COUNT = 1_000_000
MODERATE_SCORE = 25
HIGH_SCORE = 50
CRITICAL_SCORE = 75
QUIET_DAYS = 183


class LifecycleState(ParseableEnum):
    NEW = "new"
    REGULAR = "regular"
    LAPSED = "lapsed"
    RETIRED = "retired"


class DistanceBand(ParseableEnum):
    """How far the donor travels to give; unknown is scored midway."""

    NEAR = "near"
    MODERATE = "moderate"
    FAR = "far"
    UNKNOWN = "unknown"

    @property
    def points(self) -> int:
        return {DistanceBand.NEAR: 0, DistanceBand.MODERATE: 6,
                DistanceBand.FAR: 12, DistanceBand.UNKNOWN: 7}[self]


class RiskBand(ParseableEnum):
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"

    @classmethod
    def for_score(cls, score: int) -> RiskBand:
        require_int_range(score, "risk_score", minimum=0, maximum=100)
        if score >= CRITICAL_SCORE:
            return cls.CRITICAL
        if score >= HIGH_SCORE:
            return cls.HIGH
        return cls.MODERATE if score >= MODERATE_SCORE else cls.LOW


class CohortGrain(ParseableEnum):
    YEAR = "year"
    QUARTER = "quarter"


@dataclass(frozen=True)
class DeferralEpisode:
    """One temporary deferral and whether the donor came back after it.

    ``ended_on`` is when donation became possible again (the earlier
    of a lift and the deferred-until date); ``returned_on`` is the
    first donation on or after that date, or None while unreturned.
    """

    recorded_on: date
    ended_on: date | None = None
    returned_on: date | None = None


@dataclass(frozen=True)
class DonorHistory:
    """Everything retention judging needs about one donor."""

    donor_id: str
    date_of_birth: date
    donation_dates: tuple[date, ...] = ()
    component_count: int = 0
    deferral_episodes: tuple[DeferralEpisode, ...] = ()
    distance_band: DistanceBand = DistanceBand.UNKNOWN
    permanently_deferred: bool = False
    deferred_until: date | None = None
    opted_out: bool = False

    @property
    def donation_count(self) -> int:
        return len(self.donation_dates)

    @property
    def first_donation_on(self) -> date | None:
        return self.donation_dates[0] if self.donation_dates else None

    @property
    def last_donation_on(self) -> date | None:
        return self.donation_dates[-1] if self.donation_dates else None

    @property
    def deferral_count(self) -> int:
        return len(self.deferral_episodes) + int(self.permanently_deferred)

    @property
    def returned_after_deferral(self) -> bool:
        return any(episode.returned_on is not None for episode in self.deferral_episodes)

    def recency_days(self, as_of: date) -> int | None:
        last = self.last_donation_on
        return (as_of - last).days if last is not None else None

    def age_on(self, day: date) -> int:
        return age_on(self.date_of_birth, day)


def validate_history(history: DonorHistory, *, as_of: date) -> DonorHistory:
    """Refuse a history that cannot describe one donor as of a date."""
    donor_id = require_identifier(history.donor_id, "donor_id")
    if history.date_of_birth > as_of:
        reject("date of birth is after the as-of date", "future_date_of_birth")
    if tuple(sorted(history.donation_dates)) != history.donation_dates:
        reject("donation dates must be in chronological order", "donation_dates_unordered")
    if history.donation_dates and history.donation_dates[-1] > as_of:
        reject("a donation is dated after the as-of date", "future_donation")
    require_int_range(history.component_count, "component_count",
                      minimum=0, maximum=MAX_RECORDED_COUNT)
    for episode in history.deferral_episodes:
        _validate_episode(episode, as_of)
    return replace(history, donor_id=donor_id)


def _validate_episode(episode: DeferralEpisode, as_of: date) -> None:
    if episode.recorded_on > as_of:
        reject("a deferral is recorded after the as-of date", "future_deferral")
    if episode.ended_on is not None and episode.ended_on < episode.recorded_on:
        reject("a deferral ends before it was recorded", "deferral_ends_before_recorded")
    if episode.returned_on is None:
        return
    if episode.ended_on is None or episode.returned_on < episode.ended_on:
        reject("a return donation precedes the deferral ending", "return_before_deferral_end")
    if episode.returned_on > as_of:
        reject("a return donation is after the as-of date", "future_donation")


def _exact_rate(part: int, whole: int) -> Fraction | None:
    """Exact rate; an empty denominator has no rate, not zero."""
    return Fraction(part, whole) if whole else None


def require_score_floor(min_score: int) -> int:
    """A lapse-score floor is an integer in the score's own range."""
    return require_int_range(min_score, "min_score", minimum=0, maximum=100)


def require_target_limit(limit: int) -> int:
    """A targeting run chooses between one and a thousand donors."""
    return require_int_range(limit, "limit", minimum=1, maximum=1000)

