"""Donor session site assessment and ranking.

Measures, scoring, and evaluations live in
veinline.site_eval_scoring and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.site_eval_scoring import (
    DIMENSION_WEIGHTS,
    MAX_ACCESS_MINUTES,
    MAX_ATTENDEES,
    MAX_CATCHMENT,
    MAX_MINOR,
    MAX_PARKING_SPACES,
    MAX_POWER_KW,
    MAX_SESSIONS_HELD,
    MAX_SPACE_SQM,
    MAX_STATIONS,
    Recommendation,
    SiteEvaluation,
    SiteKind,
    SiteScores,
    VenueMeasures,
    score_site,
    validate_evaluation,
    validate_measures,
)
from veinline.validation import (
    exact_rate,
)

__all__ = [
    "DIMENSION_WEIGHTS",
    "DROP_OVERALL_SCORE",
    "HARD_DIMENSION_FLOOR",
    "MAX_ACCESS_MINUTES",
    "MAX_ATTENDEES",
    "MAX_CATCHMENT",
    "MAX_MINOR",
    "MAX_PARKING_SPACES",
    "MAX_POWER_KW",
    "MAX_SESSIONS_HELD",
    "MAX_SPACE_SQM",
    "MAX_STATIONS",
    "RELOCATE_WEAKEST_SCORE",
    "TRIAL_MAX_SESSIONS",
    "TRIAL_MIN_SESSIONS",
    "RankedSite",
    "Recommendation",
    "SiteAssessment",
    "SiteEvaluation",
    "SiteKind",
    "SiteScores",
    "VenueMeasures",
    "assess_site",
    "rank_sites",
    "score_site",
    "validate_evaluation",
    "validate_measures",
]

# Trial evidence thresholds: fewer sessions than the minimum cannot
# adopt a site however good they look, and a relocate-grade trial
# that has already run the maximum has had its chance to improve.
TRIAL_MIN_SESSIONS = 3
TRIAL_MAX_SESSIONS = 6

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
    drop_reasons, relocate_reasons = _reasons(
        checked, scores, yield_ratio, per_donation)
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


def _triggered(checks: tuple[tuple[str, bool], ...]) -> tuple[str, ...]:
    """Names of the checks that fired, in published order."""
    return tuple(reason for reason, hit in checks if hit)


def _reasons(evaluation: SiteEvaluation, scores: SiteScores,
             yield_ratio: Fraction,
             cost: Fraction | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(drop, relocate) reason codes that fired, each in published order."""
    ceiling = evaluation.max_cost_per_donation_minor
    drop = _triggered((
        ("power_inadequate", scores.power < HARD_DIMENSION_FLOOR),
        ("space_inadequate", scores.space < HARD_DIMENSION_FLOOR),
        ("overall_score_low", scores.overall < DROP_OVERALL_SCORE),
        ("no_donations", evaluation.donations == 0),
        ("yield_below_half_target",
         evaluation.donations > 0 and yield_ratio < Fraction(1, 2)),
        ("cost_above_double_ceiling", cost is not None and cost > 2 * ceiling),
    ))
    relocate = _triggered((
        ("overall_below_minimum", scores.overall < evaluation.min_overall_score),
        ("weakest_dimension_low", scores.weakest_score < RELOCATE_WEAKEST_SCORE),
        ("yield_below_target", evaluation.donations > 0 and yield_ratio < 1),
        ("cost_above_ceiling", cost is not None and cost > ceiling),
    ))
    return drop, relocate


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
    unsafe = scores.power < HARD_DIMENSION_FLOOR or scores.space < HARD_DIMENSION_FLOOR
    if unsafe or (evaluation.sessions_held >= TRIAL_MIN_SESSIONS
                  and recommendation is not Recommendation.KEEP
                  and not (recommendation is Recommendation.RELOCATE
                           and evaluation.sessions_held < TRIAL_MAX_SESSIONS)):
        return "reject"
    if evaluation.sessions_held < TRIAL_MIN_SESSIONS or \
            recommendation is Recommendation.RELOCATE:
        return "extend_trial"
    return "adopt"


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
