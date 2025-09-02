"""Persistence for donor retention analysis and reactivation.

Histories are assembled from the real record: donations and their
derived components up to the as-of date, temporary deferral episodes
with their return donations, the donor's standing deferral flags,
recruitment opt-out, and any recorded distance band. Snapshots and
reactivation campaigns are audited mutations; cohort and at-risk
reports are reads over the same assembled histories, so the numbers
a campaign targets by are the numbers the reports showed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline.repository import Repository
from veinline.retention import (
    DEFAULT_AT_RISK_SCORE,
    CohortCurve,
    CohortGrain,
    DeferralEpisode,
    DistanceBand,
    DonorHistory,
    LifecycleState,
    RetentionAssessment,
    ReturnAfterDeferral,
    assess_donor,
    cohort_curves,
    return_after_deferral,
)
from veinline.validation import require_int_range, validate_page


@dataclass(frozen=True)
class AtRiskReport:
    """Donors at or above a score floor, worst first, with the total."""

    as_of: date
    min_score: int
    total: int
    assessments: tuple[RetentionAssessment, ...]


@dataclass(frozen=True)
class CohortSummary:
    """Cohort curves plus the whole-base state and lifetime totals."""

    as_of: date
    grain: CohortGrain
    curves: tuple[CohortCurve, ...]
    returns: ReturnAfterDeferral
    state_counts: tuple[tuple[LifecycleState, int], ...]
    donors: int
    total_donations: int
    total_components: int


def _optional_date(raw: object) -> date | None:
    return date.fromisoformat(str(raw)) if raw else None


class RetentionStore(Repository):
    """Retention histories, snapshots, and campaigns over one store."""

    def histories(self, *, as_of: date) -> tuple[DonorHistory, ...]:
        """Every donor's retention history as of a date, in id order.

        Donations, components, and deferral episodes are filtered to
        the as-of date; standing deferral flags, opt-out, and the
        distance band are the current recorded values, because those
        tables carry no history of their own.
        """
        given: dict[str, list[date]] = {}
        for row in self._query(
                "SELECT donor_id, substr(collected_at, 1, 10) AS given_on"
                " FROM donations WHERE substr(collected_at, 1, 10) <= ?"
                " ORDER BY donor_id, given_on, donation_id", (as_of.isoformat(),)):
            given.setdefault(str(row["donor_id"]), []).append(
                date.fromisoformat(str(row["given_on"])))
        components = {str(row["donor_id"]): int(row["n"]) for row in self._query(
            "SELECT d.donor_id AS donor_id, COUNT(u.unit_id) AS n FROM donations d"
            " JOIN component_units u ON u.donation_id = d.donation_id"
            " WHERE substr(d.collected_at, 1, 10) <= ? GROUP BY d.donor_id",
            (as_of.isoformat(),))}
        episodes = self._episodes(as_of, given)
        opted_out = {str(row["donor_id"]) for row in self._query(
            "SELECT donor_id FROM contact_preferences WHERE opted_out = 1")}
        bands = {str(row["donor_id"]): DistanceBand.parse(str(row["distance_band"]))
                 for row in self._query(
                     "SELECT donor_id, distance_band FROM retention_profiles")}
        histories = []
        for row in self._query(
                "SELECT donor_id, date_of_birth, deferred_until,"
                " permanently_deferred FROM donors ORDER BY donor_id"):
            donor_id = str(row["donor_id"])
            histories.append(DonorHistory(
                donor_id, date.fromisoformat(str(row["date_of_birth"])),
                tuple(given.get(donor_id, ())), components.get(donor_id, 0),
                tuple(episodes.get(donor_id, ())),
                bands.get(donor_id, DistanceBand.UNKNOWN),
                bool(row["permanently_deferred"]),
                _optional_date(row["deferred_until"]), donor_id in opted_out))
        return tuple(histories)

    def _episodes(self, as_of: date,
                  given: dict[str, list[date]]) -> dict[str, list[DeferralEpisode]]:
        """Temporary deferrals with their first return donation each."""
        episodes: dict[str, list[DeferralEpisode]] = {}
        for row in self._query(
                "SELECT donor_id, deferred_until, recorded_on, lifted_on"
                " FROM donor_deferrals WHERE kind = 'temporary'"
                " AND recorded_on <= ? ORDER BY donor_id, recorded_on, deferral_id",
                (as_of.isoformat(),)):
            donor_id = str(row["donor_id"])
            ends = [day for day in (_optional_date(row["lifted_on"]),
                                    _optional_date(row["deferred_until"]))
                    if day is not None]
            ended = min(ends) if ends else None
            returned = None
            if ended is not None and ended <= as_of:
                returned = next((day for day in given.get(donor_id, ())
                                 if day >= ended), None)
            episodes.setdefault(donor_id, []).append(DeferralEpisode(
                date.fromisoformat(str(row["recorded_on"])), ended, returned))
        return episodes

    def assessments(self, *, as_of: date) -> tuple[RetentionAssessment, ...]:
        return tuple(assess_donor(history, as_of=as_of)
                     for history in self.histories(as_of=as_of))

    def at_risk(self, *, as_of: date, min_score: int = DEFAULT_AT_RISK_SCORE,
                limit: int = 100, offset: int = 0) -> AtRiskReport:
        """Non-retired donors scoring at or above the floor, worst first."""
        require_int_range(min_score, "min_score", minimum=0, maximum=100)
        validate_page(limit, offset)
        ranked = [item for item in self.assessments(as_of=as_of)
                  if item.state is not LifecycleState.RETIRED
                  and item.risk_score >= min_score]
        ranked.sort(key=lambda item: (-item.risk_score,
                                      -(item.recency_days or 0), item.donor_id))
        return AtRiskReport(as_of, min_score, len(ranked),
                            tuple(ranked[offset:offset + limit]))

    def cohort_summary(self, *, as_of: date,
                       grain: CohortGrain = CohortGrain.QUARTER) -> CohortSummary:
        histories = self.histories(as_of=as_of)
        counts = dict.fromkeys(LifecycleState, 0)
        for history in histories:
            counts[assess_donor(history, as_of=as_of).state] += 1
        return CohortSummary(
            as_of, grain, cohort_curves(histories, as_of=as_of, grain=grain),
            return_after_deferral(histories, as_of=as_of),
            tuple((state, counts[state]) for state in LifecycleState),
            len(histories), sum(item.donation_count for item in histories),
            sum(item.component_count for item in histories))
