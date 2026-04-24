"""Persistence for targeted donor recall campaigns.

A campaign row freezes the segment rule, channel mix, target,
capacity, budget, and stop thresholds exactly as launched; outcomes
are one immutable funnel row per campaign day. Every conversion,
cost, pacing, and stop figure is derived live by
``veinline.recall_campaigns.assess``, so stored rows can never
disagree with the arithmetic that judges them. Every write carries
actor and audit in one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.blood import BloodGroup
from veinline.recall_campaigns import (
    CampaignAssessment,
    CampaignOutcome,
    RecallCampaign,
    assess,
    validate_campaign,
    validate_outcome,
)
from veinline.repository import Repository
from veinline.validation import exact_rate, validate_page


@dataclass(frozen=True)
class RecordedCampaign:
    """A stored campaign beside its derived assessment."""

    campaign: RecallCampaign
    assessment: CampaignAssessment
    outcomes: tuple[CampaignOutcome, ...]


@dataclass(frozen=True)
class RecallSummary:
    """Aggregate standing across recorded campaigns."""

    campaigns: tuple[RecordedCampaign, ...]
    total_segment: int
    total_contacted: int
    total_usable: int
    total_target: int
    total_spend_minor: int
    below_target_campaigns: int
    stopped_campaigns: int
    overall_rate: Fraction | None
    cost_per_usable_minor: Fraction | None
    worst_progress_campaign: str | None  # lowest progress; ties by id

    @property
    def below_target(self) -> bool:
        return self.below_target_campaigns > 0


class RecallCampaignStore(Repository):
    """Recall campaigns and daily outcomes over a shared store."""

    def launch(self, campaign: RecallCampaign, *, at: datetime,
               actor: str) -> RecordedCampaign:
        """Launch one campaign, audited; duplicate ids refused."""
        with self._write(actor, at) as recorder:
            checked = validate_campaign(
                replace(campaign, recorded_at=at, actor=recorder))
            self._require_new("recall_campaigns", checked.campaign_id,
                              "duplicate_campaign")
            self._insert("recall_campaigns", checked)
            result = assess(checked, ())
            detail = (f"{checked.name} group {checked.blood_group.value}"
                      f" antigens {','.join(checked.required_antigens) or '-'}"
                      f" segment {checked.segment_size}"
                      f" target {checked.target_usable_units}"
                      f" planned {checked.mix.planned_cost_minor} minor"
                      f" pace_feasible {result.pace_feasible}")
            self._audit_event(recorder, "recall_campaign.launch",
                              checked.campaign_id, detail)
        return RecordedCampaign(checked, result, ())

    def get_campaign(self, campaign_id: str) -> RecallCampaign:
        return self._get("recall_campaigns", campaign_id.strip(),
                         "campaign_not_found", RecallCampaign)

    def outcomes(self, campaign_id: str) -> tuple[CampaignOutcome, ...]:
        return self._page("recall_campaign_outcomes",
                          {"campaign_id": campaign_id.strip()},
                          "day_index, outcome_id", CampaignOutcome,
                          limit=1000, offset=0)

    def assess_campaign(self, campaign_id: str) -> RecordedCampaign:
        campaign = self.get_campaign(campaign_id)
        outcomes = self.outcomes(campaign.campaign_id)
        return RecordedCampaign(campaign, assess(campaign, outcomes), outcomes)

    def record_outcome(self, outcome: CampaignOutcome, *, at: datetime,
                       actor: str) -> RecordedCampaign:
        """Record one day's funnel, audited; judged before the write.

        Duplicate days, days past the duration, and contacted counts
        that would exceed the segment are refused by the assessment
        over the would-be history, so nothing partial is stored.
        """
        with self._write(actor, at) as recorder:
            checked = validate_outcome(
                replace(outcome, recorded_at=at, actor=recorder))
            self._require_new("recall_campaign_outcomes", checked.outcome_id,
                              "duplicate_outcome")
            campaign = self.get_campaign(checked.campaign_id)
            history = (*self.outcomes(campaign.campaign_id), checked)
            result = assess(campaign, history)
            self._insert("recall_campaign_outcomes", checked)
            detail = (f"campaign {checked.campaign_id} day {checked.day_index}"
                      f" contacted {checked.contacted} usable {checked.usable_units}"
                      f" spend {checked.spend_minor} minor"
                      f" progress {result.target_progress}"
                      f" stop {','.join(result.stop_reasons) or '-'}")
            self._audit_event(recorder, "recall_campaign.record",
                              checked.outcome_id, detail)
        return RecordedCampaign(campaign, result, history)

    def list_campaigns(self, *, blood_group: BloodGroup | None = None,
                       limit: int = 100, offset: int = 0) -> tuple[RecordedCampaign, ...]:
        campaigns = self._page(
            "recall_campaigns",
            {"blood_group": blood_group.value if blood_group else None},
            "recorded_at, campaign_id", RecallCampaign, limit=limit, offset=offset)
        return tuple(self.assess_campaign(campaign.campaign_id)
                     for campaign in campaigns)

    def summary(self, *, blood_group: BloodGroup | None = None, limit: int = 100,
                offset: int = 0) -> RecallSummary:
        """Aggregate the listed campaigns; paging bounds the aggregate."""
        validate_page(limit, offset)
        recorded = self.list_campaigns(blood_group=blood_group,
                                       limit=limit, offset=offset)
        judged = [item.assessment for item in recorded]
        progress = [(item.target_progress, item.campaign.campaign_id)
                    for item in judged]
        contacted = sum(item.contacted for item in judged)
        usable = sum(item.usable_units for item in judged)
        spend = sum(item.spend_minor for item in judged)
        return RecallSummary(
            campaigns=recorded,
            total_segment=sum(item.campaign.segment_size for item in recorded),
            total_contacted=contacted, total_usable=usable,
            total_target=sum(item.campaign.target_usable_units for item in recorded),
            total_spend_minor=spend,
            below_target_campaigns=sum(1 for item in judged if item.below_target),
            stopped_campaigns=sum(1 for item in judged if item.should_stop),
            overall_rate=exact_rate(usable, contacted),
            cost_per_usable_minor=exact_rate(spend, usable),
            worst_progress_campaign=min(progress)[1] if progress else None)
