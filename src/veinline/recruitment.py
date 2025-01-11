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

from dataclasses import dataclass, replace
from datetime import date, datetime

from veinline.blood import BloodGroup, ComponentType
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
        reject("response time is before the invitation", "responded_before_invited")
    answered = invitation.responded_at
    if answered is None and target.is_response:
        answered = at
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
