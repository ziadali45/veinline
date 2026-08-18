"""Recall campaign outcomes and assessment.

Campaign records and segment selection live in
veinline.recall_segment and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from itertools import pairwise
from math import ceil

from veinline import validation
from veinline.failures import reject
from veinline.recall_segment import (
    CHANNELS,
    MAX_DAILY_CAPACITY,
    MAX_DURATION_DAYS,
    MAX_LAPSED_DAYS,
    MAX_MINOR,
    MAX_SEGMENT,
    ChannelMix,
    RecallCampaign,
    RecallCandidate,
    SegmentSelection,
    select_segment,
    validate_campaign,
    validate_mix,
)
from veinline.records import Noted

__all__ = [
    "CHANNELS",
    "MAX_DAILY_CAPACITY",
    "MAX_DURATION_DAYS",
    "MAX_LAPSED_DAYS",
    "MAX_MINOR",
    "MAX_SEGMENT",
    "CampaignAssessment",
    "CampaignOutcome",
    "ChannelMix",
    "FunnelTotals",
    "RecallCampaign",
    "RecallCandidate",
    "SegmentSelection",
    "assess",
    "select_segment",
    "validate_campaign",
    "validate_mix",
    "validate_outcome",
]

@dataclass(frozen=True, kw_only=True)
class FunnelTotals:
    """Funnel counts and spend, shared by a day and its assessment."""

    contacted: int
    responses: int
    bookings: int
    donations: int
    usable_units: int
    spend_minor: int


@dataclass(frozen=True, kw_only=True)
class CampaignOutcome(FunnelTotals, Noted):
    """One day's funnel counts and actual spend, in minor units."""

    outcome_id: str
    campaign_id: str
    day_index: int
    recorded_at: datetime
    actor: str


_FUNNEL = ("contacted", "responses", "bookings", "donations", "usable_units")


def validate_outcome(outcome: CampaignOutcome) -> CampaignOutcome:
    """The funnel only narrows: each stage is bounded by the last."""
    validation.require_int_range(outcome.day_index, "day_index", minimum=1,
                      maximum=MAX_DURATION_DAYS)
    for field in _FUNNEL:
        validation.require_int_range(getattr(outcome, field), field, minimum=0, maximum=MAX_SEGMENT)
    validation.require_int_range(outcome.spend_minor, "spend_minor", minimum=0, maximum=MAX_MINOR)
    for upper, lower in pairwise(_FUNNEL):
        if getattr(outcome, lower) > getattr(outcome, upper):
            reject(f"{lower} {getattr(outcome, lower)} exceeds {upper}"
                   f" {getattr(outcome, upper)}", "funnel_widens")
    return validation.cleaned_record(outcome, outcome_id=validation.require_identifier,
                          campaign_id=validation.require_identifier, actor=validation.require_text)


@dataclass(frozen=True, kw_only=True)
class CampaignAssessment(FunnelTotals):
    """Exact funnel, cost, pacing, projection, and stop verdict."""

    campaign: RecallCampaign
    days_recorded: int
    elapsed_days: int
    response_rate: Fraction | None
    booking_rate: Fraction | None
    donation_rate: Fraction | None
    usable_rate: Fraction | None
    overall_rate: Fraction | None  # usable per contacted donor
    target_progress: Fraction
    remaining_units: int
    remaining_contacts: int
    remaining_days: int
    required_usable_per_day: Fraction | None
    bookings_per_day: Fraction | None
    capacity_utilisation: Fraction | None
    capacity_headroom_per_day: Fraction | None
    planned_contacts_per_day: Fraction
    pace_feasible: bool  # required usable/day fits booking capacity
    projected_usable: Fraction | None
    contacts_needed_for_target: int | None
    days_to_target: int | None
    cost_per_contact_minor: Fraction | None
    cost_per_response_minor: Fraction | None
    cost_per_booking_minor: Fraction | None
    cost_per_donation_minor: Fraction | None
    cost_per_usable_minor: Fraction | None
    budget_used: Fraction | None
    budget_remaining_minor: int
    stop_reasons: tuple[str, ...]

    @property
    def below_target(self) -> bool:
        return self.usable_units < self.campaign.target_usable_units

    @property
    def should_stop(self) -> bool:
        return bool(self.stop_reasons)


def _stop_reasons(campaign: RecallCampaign, totals: dict[str, int], elapsed: int,
                  response_rate: Fraction | None,
                  cost_per_usable: Fraction | None) -> tuple[str, ...]:
    below = totals["usable_units"] < campaign.target_usable_units
    checks = (
        ("target_met", not below),
        ("budget_exhausted", below and totals["spend_minor"] >= campaign.budget_minor),
        ("response_below_floor", below and totals["contacted"] * 4 >= campaign.segment_size
         and response_rate is not None and response_rate < campaign.min_response_rate),
        ("cost_per_usable_above_ceiling", below and cost_per_usable is not None
         and cost_per_usable > campaign.max_cost_per_usable_minor),
        ("capacity_overrun",
         totals["bookings"] > campaign.daily_booking_capacity * elapsed),
        ("segment_exhausted", below and totals["contacted"] >= campaign.segment_size),
        ("duration_elapsed", below and elapsed >= campaign.duration_days),
    )
    return tuple(reason for reason, hit in checks if hit)


def assess(campaign: RecallCampaign,
           outcomes: tuple[CampaignOutcome, ...]) -> CampaignAssessment:
    """Judge a campaign from its daily outcomes, exactly.

    Pacing compares bookings per elapsed day with the daily booking
    capacity; the projection extends the observed usable-per-contact
    rate over the uncontacted segment. A response-rate stop only arms
    once a quarter of the segment has been contacted, so one quiet
    first day cannot kill a campaign.
    """
    checked = validate_campaign(campaign)
    days = [validate_outcome(outcome).day_index for outcome in outcomes]
    if len(set(days)) != len(days):
        reject("one outcome per campaign day", "duplicate_outcome_day")
    if days and max(days) > checked.duration_days:
        reject(f"day {max(days)} is past the {checked.duration_days}-day campaign",
               "outcome_past_duration")
    if any(outcome.campaign_id != checked.campaign_id for outcome in outcomes):
        reject("outcome belongs to another campaign", "outcome_campaign_mismatch")
    totals = {field: sum(getattr(outcome, field) for outcome in outcomes)
              for field in (*_FUNNEL, "spend_minor")}
    if totals["contacted"] > checked.segment_size:
        reject(f"contacted {totals['contacted']} exceeds segment"
               f" {checked.segment_size}", "contacted_exceeds_segment")
    elapsed = max(days, default=0)
    remaining_units = max(checked.target_usable_units - totals["usable_units"], 0)
    remaining_contacts = checked.segment_size - totals["contacted"]
    remaining_days = checked.duration_days - elapsed
    overall = validation.exact_rate(totals["usable_units"], totals["contacted"])
    response_rate = validation.exact_rate(totals["responses"], totals["contacted"])
    cost_per_usable = validation.exact_rate(totals["spend_minor"], totals["usable_units"])
    required_per_day = (Fraction(remaining_units, remaining_days)
                        if remaining_days else None)
    bookings_per_day = validation.exact_rate(totals["bookings"], elapsed)
    utilisation = (bookings_per_day / checked.daily_booking_capacity
                   if bookings_per_day is not None else None)
    headroom = (checked.daily_booking_capacity - bookings_per_day
                if bookings_per_day is not None else None)
    return CampaignAssessment(
        campaign=checked, days_recorded=len(outcomes), elapsed_days=elapsed,
        **totals,
        response_rate=response_rate,
        booking_rate=validation.exact_rate(totals["bookings"], totals["responses"]),
        donation_rate=validation.exact_rate(totals["donations"], totals["bookings"]),
        usable_rate=validation.exact_rate(totals["usable_units"], totals["donations"]),
        overall_rate=overall,
        target_progress=Fraction(totals["usable_units"], checked.target_usable_units),
        remaining_units=remaining_units, remaining_contacts=remaining_contacts,
        remaining_days=remaining_days, required_usable_per_day=required_per_day,
        bookings_per_day=bookings_per_day,
        capacity_utilisation=utilisation, capacity_headroom_per_day=headroom,
        planned_contacts_per_day=Fraction(checked.segment_size, checked.duration_days),
        pace_feasible=(remaining_units == 0 or (required_per_day is not None
                       and required_per_day <= checked.daily_booking_capacity)),
        projected_usable=(totals["usable_units"] + remaining_contacts * overall
                          if overall is not None else None),
        contacts_needed_for_target=(ceil(remaining_units / overall)
                                    if overall else None),
        days_to_target=(ceil(Fraction(remaining_units * elapsed, totals["usable_units"]))
                        if totals["usable_units"] and elapsed else None),
        cost_per_contact_minor=validation.exact_rate(totals["spend_minor"], totals["contacted"]),
        cost_per_response_minor=validation.exact_rate(totals["spend_minor"], totals["responses"]),
        cost_per_booking_minor=validation.exact_rate(totals["spend_minor"], totals["bookings"]),
        cost_per_donation_minor=validation.exact_rate(totals["spend_minor"], totals["donations"]),
        cost_per_usable_minor=cost_per_usable,
        budget_used=validation.exact_rate(totals["spend_minor"], checked.budget_minor),
        budget_remaining_minor=checked.budget_minor - totals["spend_minor"],
        stop_reasons=_stop_reasons(checked, totals, elapsed, response_rate,
                                   cost_per_usable))
