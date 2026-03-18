"""Persisted retention records: profiles, snapshots, campaigns.

The records retention stores: a donor's distance profile, a frozen
assessment snapshot for audit, and a reactivation campaign with its
ranked targets, each with its validation. Split from
``veinline.retention``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from veinline.failures import reject
from veinline.records import Noted
from veinline.retention_history import (
    MAX_RECORDED_COUNT,
    DistanceBand,
    LifecycleState,
    require_score_floor,
)
from veinline.retention_risk import RetentionAssessment
from veinline.timeutil import require_aware
from veinline.validation import (
    cleaned_record,
    require_identifier,
    require_int_range,
    require_text,
)


@dataclass(frozen=True)
class DistanceProfile(Noted):
    """A donor's recorded travel band, mirroring its table."""

    donor_id: str
    distance_band: DistanceBand
    updated_at: datetime
    actor: str


def validate_profile(profile: DistanceProfile) -> DistanceProfile:
    if profile.distance_band is DistanceBand.UNKNOWN:
        reject("recording an unknown distance band records nothing",
               "unknown_distance_band")
    require_aware(profile.updated_at)
    return cleaned_record(profile, donor_id=require_identifier,
                          actor=(require_text, "actor"))


@dataclass(frozen=True)
class RetentionSnapshot(Noted):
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
        created_at, notes=notes))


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
class ReactivationCampaign(Noted):
    """One targeting run over lapsed donors, mirroring its table."""

    campaign_id: str
    name: str
    as_of: date
    min_score: int
    target_limit: int
    target_count: int
    created_by: str
    created_at: datetime


def validate_campaign(campaign: ReactivationCampaign) -> ReactivationCampaign:
    require_score_floor(campaign.min_score)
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

