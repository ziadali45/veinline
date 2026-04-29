"""Targeted donor recall campaigns: segment, channels, funnel, pacing.

A campaign recalls lapsed donors of one exact blood group who are
typed negative for every required antigen and whose last donation
falls inside a lapsed window. The channel mix must account for the
whole segment exactly, contact by contact, and its planned cost in
minor units must fit the budget before launch. Daily outcomes record
the funnel contacted -> responses -> bookings -> donations -> usable
units; every conversion, cost-per-usable-unit, pacing, and projection
figure is an exact ``Fraction`` derived from those counts, never a
rounded float and never stored. Stop rules are named reason codes so
staff can explain why a campaign should halt.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from itertools import pairwise
from math import ceil

from veinline.blood import BloodGroup
from veinline.failures import reject
from veinline.orders import normalise_antigens
from veinline.records import Noted
from veinline.validation import (
    cleaned_record,
    exact_rate,
    require_exact_in_band,
    require_identifier,
    require_int_range,
    require_text,
)

MAX_SEGMENT = 1_000_000
MAX_LAPSED_DAYS = 3650
MAX_DURATION_DAYS = 180
MAX_DAILY_CAPACITY = 100_000
MAX_MINOR = 10**12
CHANNELS = ("sms", "email", "phone", "letter")


@dataclass(frozen=True)
class ChannelMix:
    """Contacts and per-contact minor-unit cost for each channel."""

    sms_contacts: int
    email_contacts: int
    phone_contacts: int
    letter_contacts: int
    sms_cost_minor: int
    email_cost_minor: int
    phone_cost_minor: int
    letter_cost_minor: int

    @property
    def total_contacts(self) -> int:
        return sum(getattr(self, f"{channel}_contacts") for channel in CHANNELS)

    @property
    def planned_cost_minor(self) -> int:
        return sum(getattr(self, f"{channel}_contacts")
                   * getattr(self, f"{channel}_cost_minor") for channel in CHANNELS)

    def share(self, channel: str) -> Fraction | None:
        """Exact share of the segment reached through one channel."""
        if channel not in CHANNELS:
            reject(f"unknown channel {channel!r}", "unknown_channel")
        return exact_rate(getattr(self, f"{channel}_contacts"), self.total_contacts)


def validate_mix(mix: ChannelMix, segment_size: int) -> ChannelMix:
    for channel in CHANNELS:
        require_int_range(getattr(mix, f"{channel}_contacts"), f"{channel}_contacts",
                          minimum=0, maximum=MAX_SEGMENT)
        require_int_range(getattr(mix, f"{channel}_cost_minor"), f"{channel}_cost_minor",
                          minimum=0, maximum=MAX_MINOR)
    if mix.total_contacts != segment_size:
        reject(f"channel mix contacts {mix.total_contacts} must equal segment"
               f" size {segment_size} exactly", "channel_mix_mismatch")
    return mix


@dataclass(frozen=True, kw_only=True)
class RecallCampaign(Noted):
    """One launched campaign; the mix flattens into its table row."""

    campaign_id: str
    name: str
    blood_group: BloodGroup
    required_antigens: tuple[str, ...]
    lapsed_min_days: int
    lapsed_max_days: int
    segment_size: int
    target_usable_units: int
    daily_booking_capacity: int
    duration_days: int
    budget_minor: int
    min_response_rate: Fraction
    max_cost_per_usable_minor: int
    mix: ChannelMix
    recorded_at: datetime
    actor: str


_BOUNDS = (
    ("lapsed_min_days", 1, MAX_LAPSED_DAYS), ("lapsed_max_days", 1, MAX_LAPSED_DAYS),
    ("segment_size", 1, MAX_SEGMENT), ("target_usable_units", 1, MAX_SEGMENT),
    ("daily_booking_capacity", 1, MAX_DAILY_CAPACITY),
    ("duration_days", 1, MAX_DURATION_DAYS), ("budget_minor", 0, MAX_MINOR),
    ("max_cost_per_usable_minor", 1, MAX_MINOR),
)


def validate_campaign(campaign: RecallCampaign) -> RecallCampaign:
    """Refuse a campaign whose segment, mix, or budget cannot cohere."""
    for field, low, high in _BOUNDS:
        require_int_range(getattr(campaign, field), field, minimum=low, maximum=high)
    if campaign.lapsed_min_days > campaign.lapsed_max_days:
        reject("lapsed window is inverted", "lapsed_window_inverted")
    if campaign.target_usable_units > campaign.segment_size:
        reject("target usable units cannot exceed one per segment donor",
               "target_exceeds_segment")
    require_exact_in_band(campaign.min_response_rate, "min_response_rate",
                          (Fraction(1, 1000), Fraction(1)))
    validate_mix(campaign.mix, campaign.segment_size)
    if campaign.mix.planned_cost_minor > campaign.budget_minor:
        reject(f"planned channel cost {campaign.mix.planned_cost_minor} minor"
               f" exceeds budget {campaign.budget_minor} minor", "campaign_over_budget")
    return cleaned_record(
        campaign, campaign_id=require_identifier, name=require_text, actor=require_text,
        required_antigens=normalise_antigens(campaign.required_antigens))


@dataclass(frozen=True)
class RecallCandidate:
    """One donor considered for a segment; never a name, only an id."""

    donor_id: str
    blood_group: BloodGroup
    negative_antigens: tuple[str, ...]
    days_since_last_donation: int | None  # None: never donated
    deferred: bool = False
    opted_out: bool = False


@dataclass(frozen=True)
class SegmentSelection:
    """Selected donor ids (most lapsed first) and exclusion counts."""

    selected: tuple[str, ...]
    considered: int
    opted_out: int
    deferred: int
    wrong_group: int
    antigen_mismatch: int
    never_donated: int
    too_recent: int
    too_lapsed: int

    @property
    def selected_count(self) -> int:
        return len(self.selected)


def _exclusion(campaign: RecallCampaign, donor: RecallCandidate) -> str | None:
    """First exclusion reason, in the published priority order."""
    days = donor.days_since_last_donation
    checks = (
        ("opted_out", donor.opted_out), ("deferred", donor.deferred),
        ("wrong_group", donor.blood_group is not campaign.blood_group),
        ("antigen_mismatch",
         not set(campaign.required_antigens) <= set(donor.negative_antigens)),
        ("never_donated", days is None),
        ("too_recent", days is not None and days < campaign.lapsed_min_days),
        ("too_lapsed", days is not None and days > campaign.lapsed_max_days),
    )
    return next((reason for reason, hit in checks if hit), None)


def select_segment(campaign: RecallCampaign,
                   candidates: tuple[RecallCandidate, ...]) -> SegmentSelection:
    """Exact segment: group, antigen-negative set, and lapsed window.

    Every candidate is counted once, under its first exclusion reason
    (opt-out, deferral, group, antigen, never donated, window), so
    selected plus exclusions always equals the number considered.
    """
    checked = validate_campaign(campaign)
    seen: set[str] = set()
    counts = dict.fromkeys(
        ("opted_out", "deferred", "wrong_group", "antigen_mismatch",
         "never_donated", "too_recent", "too_lapsed"), 0)
    chosen: list[RecallCandidate] = []
    for donor in candidates:
        require_identifier(donor.donor_id, "donor_id")
        if donor.donor_id in seen:
            reject(f"donor {donor.donor_id} considered twice", "duplicate_candidate")
        seen.add(donor.donor_id)
        normalise_antigens(donor.negative_antigens)
        if donor.days_since_last_donation is not None:
            require_int_range(donor.days_since_last_donation, "days_since_last_donation",
                              minimum=0, maximum=MAX_LAPSED_DAYS * 10)
        reason = _exclusion(checked, donor)
        if reason is None:
            chosen.append(donor)
        else:
            counts[reason] += 1
    chosen.sort(key=lambda donor: (-(donor.days_since_last_donation or 0), donor.donor_id))
    return SegmentSelection(
        selected=tuple(donor.donor_id for donor in chosen),
        considered=len(candidates), **counts)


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
    require_int_range(outcome.day_index, "day_index", minimum=1,
                      maximum=MAX_DURATION_DAYS)
    for field in _FUNNEL:
        require_int_range(getattr(outcome, field), field, minimum=0, maximum=MAX_SEGMENT)
    require_int_range(outcome.spend_minor, "spend_minor", minimum=0, maximum=MAX_MINOR)
    for upper, lower in pairwise(_FUNNEL):
        if getattr(outcome, lower) > getattr(outcome, upper):
            reject(f"{lower} {getattr(outcome, lower)} exceeds {upper}"
                   f" {getattr(outcome, upper)}", "funnel_widens")
    return cleaned_record(outcome, outcome_id=require_identifier,
                          campaign_id=require_identifier, actor=require_text)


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
    overall = exact_rate(totals["usable_units"], totals["contacted"])
    response_rate = exact_rate(totals["responses"], totals["contacted"])
    cost_per_usable = exact_rate(totals["spend_minor"], totals["usable_units"])
    required_per_day = (Fraction(remaining_units, remaining_days)
                        if remaining_days else None)
    bookings_per_day = exact_rate(totals["bookings"], elapsed)
    utilisation = (bookings_per_day / checked.daily_booking_capacity
                   if bookings_per_day is not None else None)
    headroom = (checked.daily_booking_capacity - bookings_per_day
                if bookings_per_day is not None else None)
    return CampaignAssessment(
        campaign=checked, days_recorded=len(outcomes), elapsed_days=elapsed,
        **totals,
        response_rate=response_rate,
        booking_rate=exact_rate(totals["bookings"], totals["responses"]),
        donation_rate=exact_rate(totals["donations"], totals["bookings"]),
        usable_rate=exact_rate(totals["usable_units"], totals["donations"]),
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
        cost_per_contact_minor=exact_rate(totals["spend_minor"], totals["contacted"]),
        cost_per_response_minor=exact_rate(totals["spend_minor"], totals["responses"]),
        cost_per_booking_minor=exact_rate(totals["spend_minor"], totals["bookings"]),
        cost_per_donation_minor=exact_rate(totals["spend_minor"], totals["donations"]),
        cost_per_usable_minor=cost_per_usable,
        budget_used=exact_rate(totals["spend_minor"], checked.budget_minor),
        budget_remaining_minor=checked.budget_minor - totals["spend_minor"],
        stop_reasons=_stop_reasons(checked, totals, elapsed, response_rate,
                                   cost_per_usable))
