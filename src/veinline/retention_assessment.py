"""One donor judged: history, lifetime value, and lapse risk.

Lifecycle and distance bands, one donor's recorded history with its
deferral episodes, and the exact integer lapse score (recency,
frequency, deferral history, distance band) with every point
explained by reason codes.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Reasoned
from veinline.timeutil import age_on
from veinline.validation import ParseableEnum, require_identifier, require_int_range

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


def require_score_floor(min_score: int) -> int:
    """A lapse-score floor is an integer in the score's own range."""
    return require_int_range(min_score, "min_score", minimum=0, maximum=100)


def require_target_limit(limit: int) -> int:
    """A targeting run chooses between one and a thousand donors."""
    return require_int_range(limit, "limit", minimum=1, maximum=1000)


@dataclass(frozen=True)
class LifetimeValue:
    """What one donor has given: donations, components, and pace."""

    donations: int
    components: int
    first_donation_on: date | None
    last_donation_on: date | None
    tenure_days: int

    @property
    def components_per_donation(self) -> Fraction | None:
        if not self.donations:
            return None
        return Fraction(self.components, self.donations)

    @property
    def donations_per_year(self) -> Fraction | None:
        """Exact annualised pace over tenure; a same-day donor has none."""
        if not self.tenure_days:
            return None
        return Fraction(self.donations * 365, self.tenure_days)

    @property
    def tier(self) -> str:
        for floor, name in ((50, "champion"), (20, "milestone"),
                            (5, "established"), (1, "emerging")):
            if self.donations >= floor:
                return name
        return "none"


def _lifetime_of(checked: DonorHistory, as_of: date) -> LifetimeValue:
    first = checked.first_donation_on
    tenure = (as_of - first).days if first is not None else 0
    return LifetimeValue(checked.donation_count, checked.component_count,
                         first, checked.last_donation_on, tenure)


def lifetime_value(history: DonorHistory, *, as_of: date) -> LifetimeValue:
    return _lifetime_of(validate_history(history, as_of=as_of), as_of)


@dataclass(frozen=True)
class RiskFactors:
    """The four exact point contributions behind one lapse score."""

    recency: int
    frequency: int
    deferral: int
    distance: int

    @property
    def total(self) -> int:
        return self.recency + self.frequency + self.deferral + self.distance


_RECENCY_TABLE = ((84, 0), (182, 10), (365, 20), (730, 30), (1824, 38))
_FREQUENCY_TABLE = ((0, 25), (1, 20), (2, 14), (4, 8), (9, 4))


def _recency_points(recency_days: int | None) -> int:
    if recency_days is None:
        return 25
    return next((points for ceiling, points in _RECENCY_TABLE if recency_days <= ceiling), 40)


def _frequency_points(donations: int) -> int:
    return next((points for ceiling, points in _FREQUENCY_TABLE if donations <= ceiling), 0)


def _deferral_points(history: DonorHistory) -> int:
    base = {0: 0, 1: 8, 2: 14}.get(history.deferral_count, 20)
    return max(0, base - 5) if history.returned_after_deferral else base


def _factors_of(checked: DonorHistory, as_of: date) -> RiskFactors:
    return RiskFactors(_recency_points(checked.recency_days(as_of)),
                       _frequency_points(checked.donation_count),
                       _deferral_points(checked), checked.distance_band.points)


def risk_factors(history: DonorHistory, *, as_of: date) -> RiskFactors:
    """Exact factors: recency /40, frequency /25, deferral /20, distance /15."""
    return _factors_of(validate_history(history, as_of=as_of), as_of)


def _state_of(checked: DonorHistory, as_of: date) -> LifecycleState:
    recency = checked.recency_days(as_of)
    if (checked.permanently_deferred or checked.age_on(as_of) > MAX_DONATION_AGE
            or (recency is not None and recency >= RETIRED_DAYS)):
        return LifecycleState.RETIRED
    if recency is not None and recency > ACTIVE_DAYS:
        return LifecycleState.LAPSED
    return LifecycleState.NEW if checked.donation_count <= 1 else LifecycleState.REGULAR


def lifecycle_state(history: DonorHistory, *, as_of: date) -> LifecycleState:
    """New, regular, lapsed, or retired, by the published boundaries."""
    return _state_of(validate_history(history, as_of=as_of), as_of)


@dataclass(frozen=True)
class RetentionAssessment(Reasoned):
    """One donor judged as of one date, with every point explained."""

    donor_id: str
    as_of: date
    state: LifecycleState
    factors: RiskFactors
    recency_days: int | None
    lifetime: LifetimeValue
    distance_band: DistanceBand
    deferral_count: int

    @property
    def risk_score(self) -> int:
        return self.factors.total

    @property
    def risk_band(self) -> RiskBand:
        return RiskBand.for_score(self.risk_score)


def _reason_codes(checked: DonorHistory, state: LifecycleState,
                  recency: int | None) -> tuple[str, ...]:
    checks = (
        (checked.donation_count == 0, "never_donated"),
        (checked.donation_count == 1, "first_time_donor"),
        (state is LifecycleState.LAPSED, "lapsed_over_a_year"),
        (state is LifecycleState.RETIRED, "retired"),
        (recency is not None and QUIET_DAYS <= recency <= ACTIVE_DAYS, "going_quiet"),
        (bool(checked.deferral_count), "deferral_history"),
        (checked.distance_band is DistanceBand.FAR, "far_distance"),
        (checked.opted_out, "opted_out"),
    )
    return tuple(code for hit, code in checks if hit)


def assess_donor(history: DonorHistory, *, as_of: date) -> RetentionAssessment:
    """Judge one donor, validating the history exactly once."""
    checked = validate_history(history, as_of=as_of)
    state, recency = _state_of(checked, as_of), checked.recency_days(as_of)
    return RetentionAssessment(
        checked.donor_id, as_of, state, _factors_of(checked, as_of), recency,
        _lifetime_of(checked, as_of), checked.distance_band,
        checked.deferral_count, reason_codes=_reason_codes(checked, state, recency))

