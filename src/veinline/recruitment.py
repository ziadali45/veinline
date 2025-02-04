"""Donor recruitment campaigns, invitations, and contact preferences.

A campaign targets one component, optionally one exact blood group and
a set of antigens donors must be typed negative for, over a calendar
window with a goal in units. Invitations move one donor through the
recruitment funnel for one campaign; a donor is invited at most once
per campaign, so the pair identifies the invitation. Contact
preferences are honoured before any invitation is issued: an opted-out
donor is never selected, and a preferred channel is the only channel
used. Progress counts are a cumulative funnel with exact fraction
conversion rates, never floats.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.donors import Donor, EligibilityPolicy
from veinline.failures import block, reject
from veinline.orders import normalise_antigens
from veinline.phenotypes import ANTIGEN_ORDER
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    ensure_transition,
    require_identifier,
    require_int_range,
    require_text,
)

MAX_GOAL_UNITS = 100_000
MAX_CAMPAIGN_DAYS = 366


class CampaignStatus(ParseableEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (CampaignStatus.COMPLETED, CampaignStatus.CANCELLED)


# A draft may be cancelled before it ever recruits; an active campaign
# completes when its window ends or is cancelled early. Terminal
# campaigns never reopen under the same identity, so their invitation
# history stays unambiguous.
CAMPAIGN_TRANSITIONS: dict[CampaignStatus, frozenset[CampaignStatus]] = {
    CampaignStatus.DRAFT: frozenset({CampaignStatus.ACTIVE, CampaignStatus.CANCELLED}),
    CampaignStatus.ACTIVE: frozenset({CampaignStatus.COMPLETED, CampaignStatus.CANCELLED}),
    CampaignStatus.COMPLETED: frozenset(),
    CampaignStatus.CANCELLED: frozenset(),
}


class ContactChannel(ParseableEnum):
    EMAIL = "email"
    SMS = "sms"
    PHONE = "phone"
    POST = "post"


@dataclass(frozen=True)
class Campaign:
    """One recruitment drive, mirroring the ``campaigns`` columns.

    ``blood_group`` is an exact target group (recruiting O- donors for
    red cells is not satisfied by O+ donors); ``None`` recruits any
    group. ``required_antigens`` are antigens invitees must be typed
    negative for, which only red-cell material can require.
    """

    campaign_id: str
    name: str
    component_type: ComponentType
    blood_group: BloodGroup | None
    required_antigens: tuple[str, ...]
    starts_on: date
    ends_on: date
    goal_units: int
    status: CampaignStatus = CampaignStatus.DRAFT
    notes: str = ""


def validate_campaign(campaign: Campaign) -> Campaign:
    """Normalise a campaign, refusing an unusable target or window."""
    campaign_id = require_identifier(campaign.campaign_id, "campaign_id")
    name = require_text(campaign.name, "campaign_name",
                        message="campaign name must not be blank")
    antigens = normalise_antigens(campaign.required_antigens)
    if antigens and campaign.component_type not in (
            ComponentType.RED_CELLS, ComponentType.WHOLE_BLOOD):
        reject(f"antigen-negative targeting does not apply to "
               f"{campaign.component_type.value} campaigns",
               "antigen_target_not_red_cells")
    if campaign.ends_on < campaign.starts_on:
        reject("campaign end must not be before its start", "bad_campaign_window")
    if (campaign.ends_on - campaign.starts_on).days + 1 > MAX_CAMPAIGN_DAYS:
        reject(f"campaign window exceeds {MAX_CAMPAIGN_DAYS} days", "campaign_window_too_long")
    require_int_range(campaign.goal_units, "goal_units", minimum=1, maximum=MAX_GOAL_UNITS)
    ordered = tuple(name for name in ANTIGEN_ORDER if name in antigens)
    return replace(campaign, campaign_id=campaign_id, name=name, required_antigens=ordered,
                   notes=campaign.notes.strip())


def transition_campaign(campaign: Campaign, target: CampaignStatus) -> Campaign:
    """Move a campaign to ``target`` if its lifecycle allows it."""
    ensure_transition(campaign.status, target, CAMPAIGN_TRANSITIONS, entity="campaign")
    return replace(campaign, status=target)


class InvitationStatus(ParseableEnum):
    INVITED = "invited"
    RESPONDED = "responded"
    BOOKED = "booked"
    DONATED = "donated"
    DECLINED = "declined"
    NO_RESPONSE = "no_response"

    @property
    def is_terminal(self) -> bool:
        return self in (InvitationStatus.DONATED, InvitationStatus.DECLINED,
                        InvitationStatus.NO_RESPONSE)

    @property
    def is_response(self) -> bool:
        """The donor answered, whatever the answer was."""
        return self in (InvitationStatus.RESPONDED, InvitationStatus.BOOKED,
                        InvitationStatus.DONATED, InvitationStatus.DECLINED)


# Booking straight from the invitation call is ordinary, so invited
# may skip responded; donated is only reachable from a booking, never
# claimed for a donor who merely answered.
INVITATION_TRANSITIONS: dict[InvitationStatus, frozenset[InvitationStatus]] = {
    InvitationStatus.INVITED: frozenset({
        InvitationStatus.RESPONDED, InvitationStatus.BOOKED, InvitationStatus.DECLINED,
        InvitationStatus.NO_RESPONSE}),
    InvitationStatus.RESPONDED: frozenset({
        InvitationStatus.BOOKED, InvitationStatus.DECLINED, InvitationStatus.NO_RESPONSE}),
    InvitationStatus.BOOKED: frozenset({
        InvitationStatus.DONATED, InvitationStatus.DECLINED, InvitationStatus.NO_RESPONSE}),
    InvitationStatus.DONATED: frozenset(),
    InvitationStatus.DECLINED: frozenset(),
    InvitationStatus.NO_RESPONSE: frozenset(),
}


@dataclass(frozen=True)
class Invitation:
    """One donor invited to one campaign, mirroring ``invitations``.

    ``responded_at`` is the first answer's instant: it is set when the
    donor first responds, books, or declines, and never moves after
    that. It stays empty for ``invited`` and for ``no_response``,
    where by definition no answer arrived.
    """

    campaign_id: str
    donor_id: str
    channel: ContactChannel
    status: InvitationStatus
    invited_at: datetime
    responded_at: datetime | None = None
    notes: str = ""


def validate_invitation(invitation: Invitation) -> Invitation:
    """Normalise an invitation, refusing inconsistent answer timing."""
    campaign_id = require_identifier(invitation.campaign_id, "campaign_id")
    donor_id = require_identifier(invitation.donor_id, "donor_id")
    require_aware(invitation.invited_at)
    answered = invitation.responded_at
    if invitation.status.is_response and answered is None:
        reject(f"a {invitation.status.value} invitation needs its response time",
               "response_without_time")
    if not invitation.status.is_response and answered is not None:
        reject(f"a {invitation.status.value} invitation cannot carry a response time",
               "response_time_without_response")
    if answered is not None:
        require_aware(answered)
        if answered < invitation.invited_at:
            reject("response time is before the invitation", "responded_before_invited")
    return replace(invitation, campaign_id=campaign_id, donor_id=donor_id,
                   notes=invitation.notes.strip())


def respond_invitation(invitation: Invitation, target: InvitationStatus,
                       *, at: datetime) -> Invitation:
    """Move an invitation through the funnel, stamping a first answer."""
    ensure_transition(invitation.status, target, INVITATION_TRANSITIONS, entity="invitation")
    require_aware(at)
    if at < invitation.invited_at:
        reject("answer recorded before the invitation was sent", "responded_before_invited")
    answered = invitation.responded_at or (at if target.is_response else None)
    return validate_invitation(replace(invitation, status=target, responded_at=answered))


@dataclass(frozen=True)
class ContactPreference:
    """How one donor may be recruited, mirroring ``contact_preferences``.

    No stored row means the default: contactable on any channel.
    ``updated_at`` is therefore empty only on that unstored default.
    """

    donor_id: str
    opted_out: bool = False
    preferred_channel: ContactChannel | None = None
    updated_at: datetime | None = None
    notes: str = ""


def validate_preference(preference: ContactPreference) -> ContactPreference:
    donor_id = require_identifier(preference.donor_id, "donor_id")
    if preference.updated_at is not None:
        require_aware(preference.updated_at)
    return replace(preference, donor_id=donor_id, notes=preference.notes.strip())


def channel_for(preference: ContactPreference, requested: ContactChannel | None) -> ContactChannel:
    """The channel an invitation must use for this donor.

    A preferred channel wins over the caller's choice and a conflicting
    explicit request is refused rather than silently overridden, so a
    donor who asked for post never receives a text.
    """
    preferred = preference.preferred_channel
    if preferred is not None and requested is not None and requested is not preferred:
        block(f"donor {preference.donor_id} asked for {preferred.value} contact, "
               f"not {requested.value}", "channel_not_preferred")
    return preferred or requested or ContactChannel.EMAIL


def _interval_refusal(campaign: Campaign, *, on: date, policy: EligibilityPolicy,
                      last_whole_blood_on: date | None, last_platelet_on: date | None,
                      platelet_donations_last_year: int) -> str | None:
    """Donation-interval refusal for the campaign's component, if any.

    Platelet campaigns follow the platelet interval and annual cap;
    every other component follows the whole-blood interval, which is
    the conservative reading for plasma and cryoprecipitate drives
    whose donors usually give whole blood between campaigns.
    """
    if campaign.component_type is ComponentType.PLATELETS:
        if platelet_donations_last_year >= policy.max_platelet_donations_per_year:
            return "platelet_annual_limit_reached"
        last_on, days, code = last_platelet_on, policy.platelet_interval_days, \
            "platelet_interval_not_met"
    else:
        last_on, days, code = last_whole_blood_on, policy.whole_blood_interval_days, \
            "whole_blood_interval_not_met"
    if last_on is not None and on < last_on + timedelta(days=days):
        return code
    return None


def _target_refusal(campaign: Campaign, donor: Donor,
                    negative_antigens: tuple[str, ...] | None) -> str | None:
    """Exact-group and typed antigen-negative target checks."""
    if campaign.blood_group is not None and donor.blood_group is not campaign.blood_group:
        return "blood_group_mismatch"
    if not campaign.required_antigens:
        return None
    if negative_antigens is None:
        return "phenotype_not_recorded"
    if not set(campaign.required_antigens) <= set(negative_antigens):
        return "antigen_not_negative"
    return None


def _donor_state_refusal(donor: Donor, on: date, policy: EligibilityPolicy) -> str | None:
    """Deferral and age-band checks for the assessment date."""
    if donor.permanently_deferred:
        return "permanently_deferred"
    if donor.deferred_until is not None and on < donor.deferred_until:
        return "temporarily_deferred"
    age = donor.age_on(on)
    if age < policy.min_age_years:
        return "under_minimum_age"
    return "over_maximum_age" if age > policy.max_age_years else None


def candidate_refusal(
    campaign: Campaign, donor: Donor, *, on: date, opted_out: bool = False,
    negative_antigens: tuple[str, ...] | None = None,
    last_whole_blood_on: date | None = None, last_platelet_on: date | None = None,
    platelet_donations_last_year: int = 0, policy: EligibilityPolicy | None = None,
) -> str | None:
    """Why ``donor`` must not be invited to ``campaign`` on ``on``.

    Returns a stable reason code, or ``None`` for a recruitable donor.
    Consent is checked first, then the campaign target (exact group,
    typed antigen-negative), then the donor's own state: deferral,
    age band, and donation interval for the target component.
    Haemoglobin and weight are assessed at attendance, not here, so a
    donor is never kept off a campaign by a stale measurement.
    """
    if opted_out:
        return "donor_opted_out"
    rules = policy or EligibilityPolicy()
    refusal = _target_refusal(campaign, donor, negative_antigens)
    if refusal is None:
        refusal = _donor_state_refusal(donor, on, rules)
    if refusal is not None:
        return refusal
    return _interval_refusal(
        campaign, on=on, policy=rules, last_whole_blood_on=last_whole_blood_on,
        last_platelet_on=last_platelet_on,
        platelet_donations_last_year=platelet_donations_last_year)


@dataclass(frozen=True)
class RecruitmentCandidate:
    """A donor selection may invite, with the channel to use."""

    donor_id: str
    blood_group: BloodGroup
    channel: ContactChannel
    last_donation_on: date | None = None


def _rate(part: int, whole: int) -> Fraction | None:
    """Exact conversion rate; an empty stage has no rate, not zero."""
    return Fraction(part, whole) if whole else None


@dataclass(frozen=True)
class CampaignProgress:
    """The cumulative recruitment funnel against the goal.

    ``invited`` counts every invitation issued; ``responded``,
    ``booked``, and ``donated`` count everyone who reached at least
    that stage, so each conversion rate divides one stage by the
    stage before it. ``declined`` and ``no_response`` are the current
    terminal counts alongside the funnel.
    """

    campaign_id: str
    goal_units: int
    invited: int
    responded: int
    booked: int
    donated: int
    declined: int
    no_response: int

    @property
    def shortfall(self) -> int:
        return max(0, self.goal_units - self.donated)

    @property
    def goal_met(self) -> bool:
        return self.donated >= self.goal_units

    @property
    def response_rate(self) -> Fraction | None:
        return _rate(self.responded, self.invited)

    @property
    def booking_rate(self) -> Fraction | None:
        return _rate(self.booked, self.responded)

    @property
    def donation_rate(self) -> Fraction | None:
        return _rate(self.donated, self.booked)

    @property
    def goal_fraction(self) -> Fraction:
        return Fraction(self.donated, self.goal_units)


def campaign_progress(campaign: Campaign,
                      statuses: Iterable[InvitationStatus]) -> CampaignProgress:
    """Fold invitation statuses into the campaign's funnel counts."""
    counts = dict.fromkeys(InvitationStatus, 0)
    for status in statuses:
        counts[status] += 1
    booked = counts[InvitationStatus.BOOKED] + counts[InvitationStatus.DONATED]
    responded = booked + counts[InvitationStatus.RESPONDED] + counts[InvitationStatus.DECLINED]
    return CampaignProgress(
        campaign_id=campaign.campaign_id, goal_units=campaign.goal_units,
        invited=sum(counts.values()), responded=responded, booked=booked,
        donated=counts[InvitationStatus.DONATED], declined=counts[InvitationStatus.DECLINED],
        no_response=counts[InvitationStatus.NO_RESPONSE])
