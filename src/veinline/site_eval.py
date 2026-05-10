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
from datetime import datetime
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    exact_rate,
    require_exact_in_band,
    require_identifier,
    require_int_range,
    require_text,
)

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


@dataclass(frozen=True)
class SiteAssessment:
    """Scores beside exact yield, cost, projection, and headroom."""

    evaluation: SiteEvaluation
    scores: SiteScores
    attendees_per_session: Fraction
    donations_per_session: Fraction
    usable_per_session: Fraction
    conversion_rate: Fraction | None  # donations per attendee
    usable_rate: Fraction | None  # usable units per donation
    usable_per_attendee: Fraction | None
    yield_vs_target: Fraction  # donations/session over its target
    cost_per_attendee_minor: Fraction | None
    cost_per_donation_minor: Fraction | None
    cost_per_usable_minor: Fraction | None
    cost_per_session_minor: Fraction
    cost_vs_ceiling: Fraction | None  # cost/donation over its ceiling
    projected_donations_per_year: Fraction
    projected_usable_per_year: Fraction
    projected_cost_per_year_minor: Fraction
    catchment_penetration: Fraction | None  # donations per catchment head
    donations_per_1000_catchment: Fraction | None
    space_per_station_sqm: Fraction
    parking_per_station: Fraction
    access_excess_minutes: int  # travel beyond target; negative is slack
    space_headroom_sqm: int
    power_headroom_kw: int
    parking_headroom_spaces: int
    catchment_gap_population: int  # target minus actual; negative is surplus
    recommendation: Recommendation
    drop_reasons: tuple[str, ...]
    relocate_reasons: tuple[str, ...]
    trial_verdict: str | None  # adopt/extend_trial/reject; None if established

    @property
    def drop_recommended(self) -> bool:
        return self.recommendation is Recommendation.DROP

    @property
    def reason_codes(self) -> tuple[str, ...]:
        """Every triggered reason, drop rules before relocate rules."""
        return self.drop_reasons + self.relocate_reasons


def assess_site(evaluation: SiteEvaluation) -> SiteAssessment:
    """Judge one evaluation: score, yield history, and cost, exactly.

    A zero denominator yields ``None``, never a fabricated zero: a
    site with no donations has no cost per donation, which the
    recommendation rules treat as its own named failure.
    """
    checked = validate_evaluation(evaluation)
    measures = checked.measures
    sessions = checked.sessions_held
    per_donation = exact_rate(checked.total_cost_minor, checked.donations)
    scores = score_site(measures)
    yield_ratio = Fraction(checked.donations,
                           sessions * checked.target_donations_per_session)
    drop_reasons = _drop_reasons(checked, scores, yield_ratio, per_donation)
    relocate_reasons = _relocate_reasons(checked, scores, yield_ratio, per_donation)
    recommendation = (Recommendation.DROP if drop_reasons else
                      Recommendation.RELOCATE if relocate_reasons
                      else Recommendation.KEEP)
    return SiteAssessment(
        evaluation=checked, scores=scores,
        attendees_per_session=Fraction(checked.attendees, sessions),
        donations_per_session=Fraction(checked.donations, sessions),
        usable_per_session=Fraction(checked.usable_units, sessions),
        conversion_rate=exact_rate(checked.donations, checked.attendees),
        usable_rate=exact_rate(checked.usable_units, checked.donations),
        usable_per_attendee=exact_rate(checked.usable_units, checked.attendees),
        yield_vs_target=yield_ratio,
        cost_per_attendee_minor=exact_rate(checked.total_cost_minor, checked.attendees),
        cost_per_donation_minor=per_donation,
        cost_per_usable_minor=exact_rate(checked.total_cost_minor, checked.usable_units),
        cost_per_session_minor=Fraction(checked.total_cost_minor, sessions),
        cost_vs_ceiling=(per_donation / checked.max_cost_per_donation_minor
                         if per_donation is not None else None),
        projected_donations_per_year=Fraction(
            checked.donations * checked.sessions_per_year, sessions),
        projected_usable_per_year=Fraction(
            checked.usable_units * checked.sessions_per_year, sessions),
        projected_cost_per_year_minor=Fraction(
            checked.total_cost_minor * checked.sessions_per_year, sessions),
        catchment_penetration=exact_rate(checked.donations,
                                         measures.catchment_population),
        donations_per_1000_catchment=exact_rate(
            checked.donations * 1000, measures.catchment_population),
        space_per_station_sqm=Fraction(measures.space_sqm, measures.donation_stations),
        parking_per_station=Fraction(measures.parking_spaces,
                                     measures.donation_stations),
        access_excess_minutes=measures.access_minutes - measures.target_access_minutes,
        space_headroom_sqm=measures.space_sqm - measures.required_space_sqm,
        power_headroom_kw=measures.available_power_kw - measures.required_power_kw,
        parking_headroom_spaces=(measures.parking_spaces
                                 - measures.required_parking_spaces),
        catchment_gap_population=(measures.target_catchment_population
                                  - measures.catchment_population),
        recommendation=recommendation, drop_reasons=drop_reasons,
        relocate_reasons=relocate_reasons,
        trial_verdict=_trial_verdict(checked, scores, recommendation))


# Recommendation thresholds, published so a verdict can be re-derived
# by hand from the payload alone. Drop rules are hard failures;
# relocate rules say the session works but the venue does not.
DROP_OVERALL_SCORE = Fraction(2, 5)
HARD_DIMENSION_FLOOR = Fraction(1, 2)  # power and space are safety-critical
RELOCATE_WEAKEST_SCORE = Fraction(3, 5)


def _drop_reasons(evaluation: SiteEvaluation, scores: SiteScores,
                  yield_ratio: Fraction,
                  cost_per_donation: Fraction | None) -> tuple[str, ...]:
    checks = (
        ("power_inadequate", scores.power < HARD_DIMENSION_FLOOR),
        ("space_inadequate", scores.space < HARD_DIMENSION_FLOOR),
        ("overall_score_low", scores.overall < DROP_OVERALL_SCORE),
        ("no_donations", evaluation.donations == 0),
        ("yield_below_half_target",
         evaluation.donations > 0 and yield_ratio < Fraction(1, 2)),
        ("cost_above_double_ceiling",
         cost_per_donation is not None
         and cost_per_donation > 2 * evaluation.max_cost_per_donation_minor),
    )
    return tuple(reason for reason, hit in checks if hit)


def _relocate_reasons(evaluation: SiteEvaluation, scores: SiteScores,
                      yield_ratio: Fraction,
                      cost_per_donation: Fraction | None) -> tuple[str, ...]:
    checks = (
        ("overall_below_minimum", scores.overall < evaluation.min_overall_score),
        ("weakest_dimension_low", scores.weakest_score < RELOCATE_WEAKEST_SCORE),
        ("yield_below_target", evaluation.donations > 0 and yield_ratio < 1),
        ("cost_above_ceiling",
         cost_per_donation is not None
         and cost_per_donation > evaluation.max_cost_per_donation_minor),
    )
    return tuple(reason for reason, hit in checks if hit)


def _trial_verdict(evaluation: SiteEvaluation, scores: SiteScores,
                   recommendation: Recommendation) -> str | None:
    """Adopt / extend / reject for a trial site; None when established.

    Unsafe power or space rejects at once, however few sessions ran.
    Otherwise a trial needs ``TRIAL_MIN_SESSIONS`` sessions before it
    can be adopted, a relocate-grade trial may extend only up to
    ``TRIAL_MAX_SESSIONS``, and a drop-grade trial is rejected.
    """
    if evaluation.kind is not SiteKind.TRIAL:
        return None
    if scores.power < HARD_DIMENSION_FLOOR or scores.space < HARD_DIMENSION_FLOOR:
        return "reject"
    if evaluation.sessions_held < TRIAL_MIN_SESSIONS:
        return "extend_trial"
    if recommendation is Recommendation.KEEP:
        return "adopt"
    if (recommendation is Recommendation.RELOCATE
            and evaluation.sessions_held < TRIAL_MAX_SESSIONS):
        return "extend_trial"
    return "reject"


@dataclass(frozen=True)
class RankedSite:
    """One site's standing: position and exact gap to the leader."""

    rank: int
    assessment: SiteAssessment
    score_gap_to_leader: Fraction


def rank_sites(assessments: tuple[SiteAssessment, ...]) -> tuple[RankedSite, ...]:
    """Rank sites best first, exactly and deterministically.

    Keep outranks relocate outranks drop; inside a recommendation
    the higher overall score wins, then higher donations per
    session, then lower cost per donation (a site with no cost per
    donation sorts last), then site and evaluation id. One entry
    per site: ranking two evaluations of one site is refused, so
    callers pass each site's latest evaluation.
    """
    site_ids = [item.evaluation.site_id for item in assessments]
    if len(set(site_ids)) != len(site_ids):
        reject("ranking holds one evaluation per site", "duplicate_site_ranking")

    def key(item: SiteAssessment) -> tuple[object, ...]:
        cost = item.cost_per_donation_minor
        return (item.recommendation.rank_order, -item.scores.overall,
                -item.donations_per_session, cost is None,
                cost if cost is not None else Fraction(0),
                item.evaluation.site_id, item.evaluation.evaluation_id)

    ordered = sorted(assessments, key=key)
    if not ordered:
        return ()
    leader = ordered[0].scores.overall
    return tuple(RankedSite(rank=position, assessment=item,
                            score_gap_to_leader=leader - item.scores.overall)
                 for position, item in enumerate(ordered, start=1))
