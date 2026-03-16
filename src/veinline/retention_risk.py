"""Lapse risk and lifetime value: one donor judged as of one date.

The exact integer lapse score (recency, frequency, deferral history,
distance band), the lifecycle state, lifetime totals, and the
assessment that explains every point with reason codes. Split from
``veinline.retention``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.records import Reasoned
from veinline.retention_history import (
    ACTIVE_DAYS,
    MAX_DONATION_AGE,
    QUIET_DAYS,
    RETIRED_DAYS,
    DistanceBand,
    DonorHistory,
    LifecycleState,
    RiskBand,
    validate_history,
)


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
        checked.deferral_count, reason_codes=_reason_codes(checked, state, recency))

