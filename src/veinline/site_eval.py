"""Donor session site evaluation: venue scoring, yield, cost, verdict.

A site is judged from measured venue facts, never impressions: how
long donors travel to reach it, the floor space and electrical power
available against what a session needs, parking, and the population
in its catchment. Each dimension scores as an exact ``Fraction``
capped at one -- surplus in one dimension cannot buy back a deficit
in another beyond its own weight -- and the weighted overall uses
published weights summing to exactly one. Yield history and money
are likewise exact: donations and usable units per session, and
minor-unit cost per donation, derive from recorded counts and spend
and are never stored as rounded floats. The keep / relocate / drop
recommendation follows named reason codes in a published order, and
a trial site additionally earns an adopt / extend / reject verdict
that respects how many trial sessions have actually run.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.validation import ParseableEnum, require_int_range

MAX_ACCESS_MINUTES = 240
MAX_SPACE_SQM = 10_000
MAX_POWER_KW = 1_000
MAX_PARKING_SPACES = 2_000
MAX_CATCHMENT = 10_000_000
MAX_STATIONS = 200
MAX_SESSIONS_HELD = 1_464
MAX_ATTENDEES = 10_000_000
MAX_MINOR = 10**12
# Trial evidence thresholds: fewer sessions than the minimum cannot
# adopt a site however good they look, and a relocate-grade trial
# that has already run the maximum has had its chance to improve.
TRIAL_MIN_SESSIONS = 3
TRIAL_MAX_SESSIONS = 6


class SiteKind(ParseableEnum):
    ESTABLISHED = "established"
    TRIAL = "trial"


class Recommendation(ParseableEnum):
    KEEP = "keep"
    RELOCATE = "relocate"
    DROP = "drop"

    @property
    def rank_order(self) -> int:
        """Ranking sorts keep before relocate before drop."""
        return _RECOMMENDATION_ORDER[self]


_RECOMMENDATION_ORDER = {Recommendation.KEEP: 0, Recommendation.RELOCATE: 1,
                         Recommendation.DROP: 2}

# Published dimension weights; they sum to exactly one, so the
# overall score is a weighted mean of the five dimension scores.
DIMENSION_WEIGHTS = (("access", Fraction(1, 4)), ("space", Fraction(1, 5)),
                     ("power", Fraction(1, 5)), ("parking", Fraction(1, 10)),
                     ("catchment", Fraction(1, 4)))


@dataclass(frozen=True)
class VenueMeasures:
    """Measured venue facts one evaluation is scored from."""

    access_minutes: int  # median donor travel time to the site
    target_access_minutes: int
    space_sqm: int
    required_space_sqm: int
    available_power_kw: int
    required_power_kw: int
    backup_power: bool  # generator/UPS able to carry the session
    parking_spaces: int
    required_parking_spaces: int
    catchment_population: int
    target_catchment_population: int
    donation_stations: int


_MEASURE_BOUNDS = (
    ("access_minutes", 1, MAX_ACCESS_MINUTES),
    ("target_access_minutes", 1, MAX_ACCESS_MINUTES),
    ("space_sqm", 1, MAX_SPACE_SQM), ("required_space_sqm", 1, MAX_SPACE_SQM),
    ("available_power_kw", 0, MAX_POWER_KW),
    ("required_power_kw", 1, MAX_POWER_KW),
    ("parking_spaces", 0, MAX_PARKING_SPACES),
    ("required_parking_spaces", 1, MAX_PARKING_SPACES),
    ("catchment_population", 0, MAX_CATCHMENT),
    ("target_catchment_population", 1, MAX_CATCHMENT),
    ("donation_stations", 1, MAX_STATIONS),
)


def validate_measures(measures: VenueMeasures) -> VenueMeasures:
    """Refuse measures that cannot describe a real venue."""
    for field, low, high in _MEASURE_BOUNDS:
        require_int_range(getattr(measures, field), field, minimum=low, maximum=high)
    return measures


def _capped(numerator: int, denominator: int) -> Fraction:
    """Exact ratio capped at one: surplus earns no extra credit."""
    return min(Fraction(1), Fraction(numerator, denominator))


@dataclass(frozen=True)
class SiteScores:
    """Exact dimension scores, weighted overall, and the weakest link."""

    access: Fraction
    space: Fraction
    power: Fraction
    parking: Fraction
    catchment: Fraction
    overall: Fraction
    weakest_dimension: str
    weakest_score: Fraction

    def dimension(self, name: str) -> Fraction:
        return getattr(self, name)  # type: ignore[no-any-return]


def score_site(measures: VenueMeasures) -> SiteScores:
    """Score a venue exactly from its measures.

    Access inverts: travelling half the target time scores one,
    twice the target scores a half. Power without backup is halved
    after capping, because a session that dies with the mains is
    only half provisioned however large the supply. The weakest
    dimension is the lowest score, ties broken by the published
    dimension order so the answer is reproducible by hand.
    """
    checked = validate_measures(measures)
    scores = {
        "access": _capped(checked.target_access_minutes, checked.access_minutes),
        "space": _capped(checked.space_sqm, checked.required_space_sqm),
        "power": _capped(checked.available_power_kw, checked.required_power_kw)
        * (Fraction(1) if checked.backup_power else Fraction(1, 2)),
        "parking": _capped(checked.parking_spaces, checked.required_parking_spaces),
        "catchment": _capped(checked.catchment_population,
                             checked.target_catchment_population),
    }
    overall = sum((weight * scores[name] for name, weight in DIMENSION_WEIGHTS),
                  Fraction(0))
    weakest = min(DIMENSION_WEIGHTS, key=lambda item: scores[item[0]])[0]
    return SiteScores(**scores, overall=overall, weakest_dimension=weakest,
                      weakest_score=scores[weakest])
