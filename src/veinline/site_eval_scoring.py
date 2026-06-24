"""Donor session site measures, scoring, and evaluations.

Split from veinline.site_eval, which keeps assessment, trial
verdicts, and ranking and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_exact_in_band,
    require_identifier,
    require_int_range,
    require_text,
)

MAX_MINOR = 10**12


MAX_ACCESS_MINUTES = 240


MAX_SPACE_SQM = 10_000


MAX_POWER_KW = 1_000


MAX_PARKING_SPACES = 2_000


MAX_CATCHMENT = 10_000_000


MAX_STATIONS = 200


MAX_SESSIONS_HELD = 1_464


MAX_ATTENDEES = 10_000_000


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


@dataclass(frozen=True, kw_only=True)
class SiteEvaluation(Noted):
    """One recorded evaluation; measures flatten into its table row.

    Yield history is the aggregate over ``sessions_held`` sessions at
    the site and ``total_cost_minor`` is what those sessions cost in
    minor units, so every per-session and per-donation figure is an
    exact division of recorded totals. Thresholds travel with the
    record: a later policy change never re-judges an old evaluation
    under rules it was not recorded against.
    """

    evaluation_id: str
    site_id: str
    site_name: str
    kind: SiteKind
    measures: VenueMeasures
    sessions_held: int
    attendees: int
    donations: int
    usable_units: int
    total_cost_minor: int
    sessions_per_year: int
    target_donations_per_session: int
    max_cost_per_donation_minor: int
    min_overall_score: Fraction
    recorded_at: datetime
    actor: str


_HISTORY_BOUNDS = (
    ("sessions_held", 1, MAX_SESSIONS_HELD), ("attendees", 0, MAX_ATTENDEES),
    ("donations", 0, MAX_ATTENDEES), ("usable_units", 0, MAX_ATTENDEES),
    ("total_cost_minor", 0, MAX_MINOR), ("sessions_per_year", 1, MAX_SESSIONS_HELD),
    ("target_donations_per_session", 1, MAX_ATTENDEES),
    ("max_cost_per_donation_minor", 1, MAX_MINOR),
)


def validate_evaluation(evaluation: SiteEvaluation) -> SiteEvaluation:
    """Refuse a history that cannot have happened as recorded."""
    for field, low, high in _HISTORY_BOUNDS:
        require_int_range(getattr(evaluation, field), field, minimum=low, maximum=high)
    if evaluation.donations > evaluation.attendees:
        reject(f"donations {evaluation.donations} exceed attendees"
               f" {evaluation.attendees}", "donations_exceed_attendees")
    if evaluation.usable_units > evaluation.donations:
        reject(f"usable units {evaluation.usable_units} exceed donations"
               f" {evaluation.donations}", "usable_exceeds_donations")
    require_exact_in_band(evaluation.min_overall_score, "min_overall_score",
                          (Fraction(1, 10), Fraction(1)))
    return cleaned_record(
        evaluation, evaluation_id=require_identifier, site_id=require_identifier,
        site_name=require_text, actor=require_text,
        measures=validate_measures(evaluation.measures))

