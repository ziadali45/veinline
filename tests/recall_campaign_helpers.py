"""Shared recall-campaign fixtures, hand-checked.

Segment 1000 O- donors, K- and Fya-negative, lapsed 180..720 days.
Mix sms 400 @5, email 300 @2, phone 200 @50, letter 100 @80 minor
plans 2000+600+10000+8000 = 20600 minor against a 30000 budget.
Target 80 usable units over 14 days at 40 bookings/day capacity.
Day-1 outcome 250 contacted, 75 responses, 50 bookings, 40
donations, 36 usable, 6000 minor spent: rates 3/10, 2/3, 4/5, 9/10,
overall 18/125, cost per usable 500/3 minor.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

from veinline.blood import BloodGroup
from veinline.recall_campaigns import (
    CampaignOutcome,
    ChannelMix,
    RecallCampaign,
    RecallCandidate,
)

AT = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def make_mix(**changes: object) -> ChannelMix:
    mix = ChannelMix(sms_contacts=400, email_contacts=300, phone_contacts=200,
                     letter_contacts=100, sms_cost_minor=5, email_cost_minor=2,
                     phone_cost_minor=50, letter_cost_minor=80)
    return replace(mix, **changes)  # type: ignore[arg-type]


def make_campaign(campaign_id: str = "RC-1", **changes: object) -> RecallCampaign:
    campaign = RecallCampaign(
        campaign_id=campaign_id, name="O-neg K-neg winter recall",
        blood_group=BloodGroup.O_NEG, required_antigens=("K", "Fya"),
        lapsed_min_days=180, lapsed_max_days=720, segment_size=1000,
        target_usable_units=80, daily_booking_capacity=40, duration_days=14,
        budget_minor=30_000, min_response_rate=Fraction(1, 5),
        max_cost_per_usable_minor=500, mix=make_mix(), recorded_at=AT,
        actor="ops-1")
    return replace(campaign, **changes)  # type: ignore[arg-type]


def make_candidate(donor_id: str = "D-1", **changes: object) -> RecallCandidate:
    candidate = RecallCandidate(
        donor_id=donor_id, blood_group=BloodGroup.O_NEG,
        negative_antigens=("K", "Fya", "Jka"), days_since_last_donation=400)
    return replace(candidate, **changes)  # type: ignore[arg-type]


def make_outcome(outcome_id: str = "OUT-1", **changes: object) -> CampaignOutcome:
    outcome = CampaignOutcome(
        outcome_id=outcome_id, campaign_id="RC-1", day_index=1, contacted=250,
        responses=75, bookings=50, donations=40, usable_units=36,
        spend_minor=6000, recorded_at=AT, actor="ops-1")
    return replace(outcome, **changes)  # type: ignore[arg-type]
