"""Donor retention: lifecycle, lapse risk, cohorts, reactivation.

Retention is judged as of one date from the donor's whole recorded
history up to that date. The lapse score is an exact integer sum of
four published factors (recency, frequency, deferral history, and
distance band) so staff can explain every point; cohort and return
rates are exact fractions, never floats. A donor who has not given
for five years, is permanently deferred, or is past the maximum
donation age is retired, not merely lapsed, and is never targeted.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from fractions import Fraction

from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_identifier,
    require_int_range,
    require_text,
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
        years = day.year - self.date_of_birth.year
        if (day.month, day.day) < (self.date_of_birth.month, self.date_of_birth.day):
            years -= 1
        return years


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
    return next((points for ceiling, points in _RECENCY_TABLE
                 if recency_days <= ceiling), 40)


def _frequency_points(donations: int) -> int:
    return next((points for ceiling, points in _FREQUENCY_TABLE
                 if donations <= ceiling), 0)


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
class RetentionAssessment:
    """One donor judged as of one date, with every point explained."""

    donor_id: str
    as_of: date
    state: LifecycleState
    factors: RiskFactors
    recency_days: int | None
    lifetime: LifetimeValue
    distance_band: DistanceBand
    deferral_count: int
    reason_codes: tuple[str, ...]

    @property
    def risk_score(self) -> int:
        return self.factors.total

    @property
    def risk_band(self) -> RiskBand:
        return RiskBand.for_score(self.risk_score)


def _reason_codes(checked: DonorHistory, state: LifecycleState,
                  recency: int | None) -> tuple[str, ...]:
    reasons: list[str] = []
    if checked.donation_count == 0:
        reasons.append("never_donated")
    elif checked.donation_count == 1:
        reasons.append("first_time_donor")
    if state is LifecycleState.LAPSED:
        reasons.append("lapsed_over_a_year")
    if state is LifecycleState.RETIRED:
        reasons.append("retired")
    if recency is not None and QUIET_DAYS <= recency <= ACTIVE_DAYS:
        reasons.append("going_quiet")
    if checked.deferral_count:
        reasons.append("deferral_history")
    if checked.distance_band is DistanceBand.FAR:
        reasons.append("far_distance")
    if checked.opted_out:
        reasons.append("opted_out")
    return tuple(reasons)


def assess_donor(history: DonorHistory, *, as_of: date) -> RetentionAssessment:
    """Judge one donor, validating the history exactly once."""
    checked = validate_history(history, as_of=as_of)
    state, recency = _state_of(checked, as_of), checked.recency_days(as_of)
    return RetentionAssessment(
        checked.donor_id, as_of, state, _factors_of(checked, as_of), recency,
        _lifetime_of(checked, as_of), checked.distance_band,
        checked.deferral_count, _reason_codes(checked, state, recency))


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


def _median(values: list[int]) -> Fraction | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return Fraction(ordered[middle])
    return Fraction(ordered[middle - 1] + ordered[middle], 2)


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
    return ReturnAfterDeferral(ended, len(waits), _median(waits))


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


@dataclass(frozen=True)
class DistanceProfile:
    """A donor's recorded travel band, mirroring its table."""

    donor_id: str
    distance_band: DistanceBand
    updated_at: datetime
    actor: str
    notes: str = ""


def validate_profile(profile: DistanceProfile) -> DistanceProfile:
    if profile.distance_band is DistanceBand.UNKNOWN:
        reject("recording an unknown distance band records nothing",
               "unknown_distance_band")
    require_aware(profile.updated_at)
    return cleaned_record(profile, donor_id=require_identifier,
                          actor=(require_text, "actor"))


@dataclass(frozen=True)
class RetentionSnapshot:
    """One donor's retention judgement frozen at a date, for audit.

    The factor points are stored beside the score so a later reader
    can see exactly why the donor was judged at risk that day, even
    after their history has moved on.
    """

    snapshot_id: str
    donor_id: str
    as_of: date
    lifecycle_state: LifecycleState
    risk_score: int
    recency_points: int
    frequency_points: int
    deferral_points: int
    distance_points: int
    distance_band: DistanceBand
    donation_count: int
    component_count: int
    first_donation_on: date | None
    last_donation_on: date | None
    deferral_count: int
    actor: str
    created_at: datetime
    notes: str = ""

    @property
    def risk_band(self) -> RiskBand:
        return RiskBand.for_score(self.risk_score)


def snapshot_from(assessment: RetentionAssessment, *, snapshot_id: str,
                  actor: str, created_at: datetime,
                  notes: str = "") -> RetentionSnapshot:
    """Freeze an assessment as a snapshot record."""
    factors = assessment.factors
    lifetime = assessment.lifetime
    return validate_snapshot(RetentionSnapshot(
        snapshot_id, assessment.donor_id, assessment.as_of, assessment.state,
        assessment.risk_score, factors.recency, factors.frequency,
        factors.deferral, factors.distance, assessment.distance_band,
        lifetime.donations, lifetime.components, lifetime.first_donation_on,
        lifetime.last_donation_on, assessment.deferral_count, actor,
        created_at, notes))


def validate_snapshot(snapshot: RetentionSnapshot) -> RetentionSnapshot:
    points = (snapshot.recency_points, snapshot.frequency_points,
              snapshot.deferral_points, snapshot.distance_points)
    caps = (40, 25, 20, 15)
    for value, cap, field in zip(points, caps,
                                 ("recency", "frequency", "deferral", "distance"),
                                 strict=True):
        require_int_range(value, f"{field}_points", minimum=0, maximum=cap)
    if sum(points) != snapshot.risk_score:
        reject("snapshot score must equal its factor points", "snapshot_score_mismatch")
    for field in ("donation_count", "component_count", "deferral_count"):
        require_int_range(getattr(snapshot, field), field,
                          minimum=0, maximum=MAX_RECORDED_COUNT)
    first, last = snapshot.first_donation_on, snapshot.last_donation_on
    if bool(snapshot.donation_count) != (first is not None and last is not None):
        reject("snapshot donation dates disagree with its count",
               "snapshot_dates_mismatch")
    if first is not None and last is not None and not first <= last <= snapshot.as_of:
        reject("snapshot donation dates are out of order", "snapshot_dates_mismatch")
    require_aware(snapshot.created_at)
    return cleaned_record(snapshot, snapshot_id=require_identifier,
                          donor_id=require_identifier, actor=(require_text, "actor"))


@dataclass(frozen=True)
class ReactivationCampaign:
    """One targeting run over lapsed donors, mirroring its table."""

    campaign_id: str
    name: str
    as_of: date
    min_score: int
    target_limit: int
    target_count: int
    created_by: str
    created_at: datetime
    notes: str = ""


def validate_campaign(campaign: ReactivationCampaign) -> ReactivationCampaign:
    require_int_range(campaign.min_score, "min_score", minimum=0, maximum=100)
    require_int_range(campaign.target_limit, "target_limit",
                      minimum=1, maximum=1000)
    require_int_range(campaign.target_count, "target_count",
                      minimum=0, maximum=campaign.target_limit)
    require_aware(campaign.created_at)
    return cleaned_record(campaign, campaign_id=require_identifier,
                          name=require_text, created_by=(require_text, "actor"))


@dataclass(frozen=True)
class CampaignTarget:
    """One donor chosen by one campaign, with the snapshot behind it."""

    campaign_id: str
    donor_id: str
    target_rank: int
    risk_score: int
    lifecycle_state: LifecycleState
    reason_codes: tuple[str, ...]
    snapshot_id: str


def validate_target(target: CampaignTarget) -> CampaignTarget:
    require_int_range(target.target_rank, "target_rank", minimum=1, maximum=1000)
    require_int_range(target.risk_score, "risk_score", minimum=0, maximum=100)
    if target.lifecycle_state is not LifecycleState.LAPSED:
        reject("only lapsed donors are reactivation targets", "target_not_lapsed")
    return cleaned_record(target, campaign_id=require_identifier,
                          donor_id=require_identifier,
                          snapshot_id=require_identifier)
