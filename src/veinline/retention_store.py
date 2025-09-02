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
from datetime import date, datetime

from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository
from veinline.retention import (
    DEFAULT_AT_RISK_SCORE,
    CampaignTarget,
    CohortCurve,
    CohortGrain,
    DeferralEpisode,
    DistanceBand,
    DistanceProfile,
    DonorHistory,
    LifecycleState,
    ReactivationCampaign,
    RetentionAssessment,
    RetentionSnapshot,
    ReturnAfterDeferral,
    assess_donor,
    cohort_curves,
    return_after_deferral,
    select_targets,
    snapshot_from,
    validate_campaign,
    validate_profile,
    validate_target,
)
from veinline.timeutil import format_datetime, utc_now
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


@dataclass(frozen=True)
class CampaignResult:
    """A created campaign with its ranked targets and snapshots."""

    campaign: ReactivationCampaign
    targets: tuple[CampaignTarget, ...]
    snapshots: tuple[RetentionSnapshot, ...]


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

    def get_profile(self, donor_id: str) -> DistanceProfile | None:
        self._store.get_donor(donor_id.strip())
        row = self._query_one(
            "SELECT * FROM retention_profiles WHERE donor_id = ?",
            (donor_id.strip(),))
        return None if row is None else from_row(DistanceProfile, row)

    def record_distance(self, donor_id: str, band: DistanceBand, *, actor: str,
                        at: datetime | None = None,
                        notes: str = "") -> DistanceProfile:
        """Record how far a donor travels; one audited upsert."""
        profile = validate_profile(DistanceProfile(
            donor_id, band, at or utc_now(), actor, notes))
        with self._write(actor, at=profile.updated_at) as recorder:
            self._store.get_donor(profile.donor_id)
            self._upsert_profile(profile)
            self._audit(recorder, "retention.distance_recorded",
                        "retention_profile", profile.donor_id, band.value)
        stored = self.get_profile(profile.donor_id)
        if stored is None:  # the upsert above just wrote it
            block(f"distance profile for {profile.donor_id} vanished",
                  "retention_profile_missing")
        return stored

    def _upsert_profile(self, profile: DistanceProfile) -> None:
        self._execute(
            "INSERT INTO retention_profiles"
            " (donor_id, distance_band, updated_at, actor, notes)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (donor_id) DO UPDATE SET"
            " distance_band = excluded.distance_band,"
            " updated_at = excluded.updated_at, actor = excluded.actor,"
            " notes = excluded.notes",
            (profile.donor_id, profile.distance_band.value,
             format_datetime(profile.updated_at), profile.actor, profile.notes))

    def _history_for(self, donor_id: str, as_of: date) -> DonorHistory:
        self._store.get_donor(donor_id.strip())
        return next(item for item in self.histories(as_of=as_of)
                    if item.donor_id == donor_id.strip())

    def snapshot_donor(self, donor_id: str, *, as_of: date, actor: str,
                       at: datetime | None = None, snapshot_id: str | None = None,
                       notes: str = "") -> RetentionSnapshot:
        """Freeze one donor's judgement at a date (append-only)."""
        moment = at or utc_now()
        with self._write(actor, at=moment) as recorder:
            history = self._history_for(donor_id, as_of)
            assessment = assess_donor(history, as_of=as_of)
            snapshot = self._insert_snapshot(
                assessment, actor=recorder, at=moment,
                snapshot_id=snapshot_id, notes=notes)
            self._audit(recorder, "retention.snapshot_recorded",
                        "retention_snapshot", snapshot.snapshot_id,
                        f"{snapshot.donor_id} {snapshot.lifecycle_state.value}"
                        f" score {snapshot.risk_score} as of {as_of.isoformat()}")
        return snapshot

    def _insert_snapshot(self, assessment: RetentionAssessment, *, actor: str,
                         at: datetime, snapshot_id: str | None = None,
                         notes: str = "") -> RetentionSnapshot:
        chosen_id = snapshot_id or self._next_derived_id(
            "retention_snapshots", "donor_id", assessment.donor_id, "RET-SNAP")
        snapshot = snapshot_from(assessment, snapshot_id=chosen_id,
                                 actor=actor, created_at=at, notes=notes)
        self._require_new("retention_snapshots", snapshot.snapshot_id,
                          "duplicate_retention_snapshot")
        self._insert("retention_snapshots", snapshot)
        return snapshot

    def list_snapshots(self, *, donor_id: str | None = None, limit: int = 100,
                       offset: int = 0) -> tuple[RetentionSnapshot, ...]:
        return self._page("retention_snapshots", {"donor_id": donor_id},
                          "as_of, donor_id", RetentionSnapshot,
                          limit=limit, offset=offset)

    def get_campaign(self, campaign_id: str) -> ReactivationCampaign:
        return self._get("reactivation_campaigns", campaign_id.strip(),
                         "reactivation_campaign_not_found", ReactivationCampaign)

    def list_campaigns(self, *, limit: int = 100,
                       offset: int = 0) -> tuple[ReactivationCampaign, ...]:
        return self._page("reactivation_campaigns", {}, "as_of, campaign_id",
                          ReactivationCampaign, limit=limit, offset=offset)

    def list_targets(self, campaign_id: str) -> tuple[CampaignTarget, ...]:
        campaign = self.get_campaign(campaign_id)
        return self._query_records(
            CampaignTarget,
            "SELECT * FROM reactivation_targets WHERE campaign_id = ?"
            " ORDER BY target_rank", (campaign.campaign_id,))

    def create_campaign(self, campaign_id: str, name: str, *, as_of: date,
                        actor: str, min_score: int = DEFAULT_AT_RISK_SCORE,
                        limit: int = 100, at: datetime | None = None,
                        distances: dict[str, DistanceBand] | None = None,
                        notes: str = "") -> CampaignResult:
        """Target lapsed donors, freezing a snapshot behind each choice.

        Distance bands supplied here are recorded first (audited), so
        the scoring that ranks targets uses them and later reports
        keep them. Nobody targetable is a refusal, not an empty
        campaign; the whole run is one transaction.
        """
        moment = at or utc_now()
        require_int_range(min_score, "min_score", minimum=0, maximum=100)
        require_int_range(limit, "limit", minimum=1, maximum=1000)
        with self._write(actor, at=moment) as creator:
            self._require_new("reactivation_campaigns", campaign_id.strip(),
                              "duplicate_reactivation_campaign")
            for donor_id, band in sorted((distances or {}).items()):
                profile = validate_profile(DistanceProfile(
                    donor_id, band, moment, creator))
                self._store.get_donor(profile.donor_id)
                self._upsert_profile(profile)
                self._audit(creator, "retention.distance_recorded",
                            "retention_profile", profile.donor_id, band.value)
            chosen = select_targets(self.histories(as_of=as_of), as_of=as_of,
                                    min_score=min_score, limit=limit)
            if not chosen:
                block("no lapsed donor meets the reactivation rules"
                      f" as of {as_of.isoformat()}", "no_reactivation_targets")
            campaign = validate_campaign(ReactivationCampaign(
                campaign_id, name, as_of, min_score, limit, len(chosen),
                creator, moment, notes))
            self._insert("reactivation_campaigns", campaign)
            targets, snapshots = self._record_targets(
                campaign, chosen, actor=creator, at=moment)
            self._audit(creator, "retention.campaign_created",
                        "reactivation_campaign", campaign.campaign_id,
                        f"{campaign.name}; {len(chosen)} targets"
                        f" at score >= {min_score} as of {as_of.isoformat()}")
        return CampaignResult(campaign, targets, snapshots)

    def _record_targets(self, campaign: ReactivationCampaign,
                        chosen: tuple[RetentionAssessment, ...], *, actor: str,
                        at: datetime) -> tuple[tuple[CampaignTarget, ...],
                                                tuple[RetentionSnapshot, ...]]:
        targets, snapshots = [], []
        for rank, assessment in enumerate(chosen, start=1):
            snapshot = self._insert_snapshot(assessment, actor=actor, at=at)
            target = validate_target(CampaignTarget(
                campaign.campaign_id, assessment.donor_id, rank,
                assessment.risk_score, assessment.state,
                assessment.reason_codes, snapshot.snapshot_id))
            self._insert("reactivation_targets", target)
            targets.append(target)
            snapshots.append(snapshot)
        return tuple(targets), tuple(snapshots)
