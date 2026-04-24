"""Recall campaign store: launch, record, summary, audit, refusals."""

from __future__ import annotations

from fractions import Fraction

from conftest import refused
from recall_campaign_helpers import AT, make_campaign, make_outcome
from veinline.blood import BloodGroup
from veinline.recall_campaigns_store import RecallCampaignStore
from veinline.store import Store


def _launched(store: Store) -> RecallCampaignStore:
    campaigns = RecallCampaignStore(store)
    campaigns.launch(make_campaign(), at=AT, actor="ops-1")
    return campaigns


def test_launch_record_round_trip_and_audit(store: Store) -> None:
    campaigns = _launched(store)
    recorded = campaigns.record_outcome(make_outcome(), at=AT, actor="ops-2")
    assert recorded.assessment.usable_units == 36
    assert recorded.assessment.cost_per_usable_minor == Fraction(500, 3)
    fetched = campaigns.assess_campaign("RC-1")
    assert fetched.campaign == make_campaign()
    assert fetched.outcomes == (make_outcome(actor="ops-2"),)
    actions = [row["action"] for row in store.query(
        "SELECT action FROM audit_log ORDER BY audit_id")]
    assert actions == ["recall_campaign.launch", "recall_campaign.record"]
    actors = [row["actor"] for row in store.query(
        "SELECT actor FROM audit_log ORDER BY audit_id")]
    assert actors == ["ops-1", "ops-2"]


def test_summary_aggregates_exactly(store: Store) -> None:
    campaigns = _launched(store)
    campaigns.launch(make_campaign("RC-2", blood_group=BloodGroup.A_NEG),
                     at=AT, actor="ops-1")
    campaigns.record_outcome(make_outcome(), at=AT, actor="ops-1")
    summary = campaigns.summary()
    assert summary.total_segment == 2000 and summary.total_contacted == 250
    assert summary.total_usable == 36 and summary.total_target == 160
    assert summary.total_spend_minor == 6000
    assert summary.below_target_campaigns == 2 and summary.below_target is True
    assert summary.stopped_campaigns == 1  # RC-1 capacity overrun only
    assert summary.overall_rate == Fraction(18, 125)
    assert summary.cost_per_usable_minor == Fraction(500, 3)
    assert summary.worst_progress_campaign == "RC-2"
    only_a = campaigns.summary(blood_group=BloodGroup.A_NEG)
    assert [item.campaign.campaign_id for item in only_a.campaigns] == ["RC-2"]
    assert only_a.overall_rate is None


def test_store_refusals_leave_nothing_partial(store: Store) -> None:
    campaigns = _launched(store)
    refused("duplicate_campaign", lambda: campaigns.launch(
        make_campaign(), at=AT, actor="ops-1"))
    refused("campaign_not_found", lambda: campaigns.assess_campaign("RC-9"))
    refused("campaign_not_found", lambda: campaigns.record_outcome(
        make_outcome(campaign_id="RC-9"), at=AT, actor="ops-1"))
    campaigns.record_outcome(make_outcome(), at=AT, actor="ops-1")
    refused("duplicate_outcome", lambda: campaigns.record_outcome(
        make_outcome(day_index=2), at=AT, actor="ops-1"))
    refused("duplicate_outcome_day", lambda: campaigns.record_outcome(
        make_outcome("OUT-2"), at=AT, actor="ops-1"))
    refused("contacted_exceeds_segment", lambda: campaigns.record_outcome(
        make_outcome("OUT-3", day_index=2, contacted=751, responses=10,
                     bookings=5, donations=4, usable_units=3),
        at=AT, actor="ops-1"))
    assert len(campaigns.outcomes("RC-1")) == 1
    refused("blank_actor", lambda: campaigns.launch(
        make_campaign("RC-3"), at=AT, actor="  "))
