"""Recruitment campaigns and invitations.

Split from veinline.recruitment, which keeps contact preferences,
candidate selection, and progress and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime

from veinline import validation
from veinline.blood import BloodGroup, ComponentType
from veinline.failures import reject
from veinline.orders import normalise_antigens
from veinline.phenotypes import ANTIGEN_ORDER
from veinline.records import Noted
from veinline.timeutil import require_aware

MAX_GOAL_UNITS = 100_000


MAX_CAMPAIGN_DAYS = 366


class CampaignStatus(validation.ParseableEnum):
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


class ContactChannel(validation.ParseableEnum):
    EMAIL = "email"
    SMS = "sms"
    PHONE = "phone"
    POST = "post"


@dataclass(frozen=True)
class Campaign(Noted):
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


def validate_campaign(campaign: Campaign) -> Campaign:
    """Normalise a campaign, refusing an unusable target or window."""
    campaign_id = validation.require_identifier(campaign.campaign_id, "campaign_id")
    name = validation.require_text(campaign.name, "campaign_name",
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
    validation.require_int_range(
        campaign.goal_units, "goal_units", minimum=1, maximum=MAX_GOAL_UNITS)
    ordered = tuple(name for name in ANTIGEN_ORDER if name in antigens)
    return replace(campaign, campaign_id=campaign_id, name=name, required_antigens=ordered,
                   notes=campaign.notes.strip())


def transition_campaign(campaign: Campaign, target: CampaignStatus) -> Campaign:
    """Move a campaign to ``target`` if its lifecycle allows it."""
    validation.ensure_transition(campaign.status, target, CAMPAIGN_TRANSITIONS, entity="campaign")
    return replace(campaign, status=target)


class InvitationStatus(validation.ParseableEnum):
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
class Invitation(Noted):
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


def validate_invitation(invitation: Invitation) -> Invitation:
    """Normalise an invitation, refusing inconsistent answer timing."""
    campaign_id = validation.require_identifier(invitation.campaign_id, "campaign_id")
    donor_id = validation.require_identifier(invitation.donor_id, "donor_id")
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
    validation.ensure_transition(
        invitation.status, target, INVITATION_TRANSITIONS, entity="invitation")
    require_aware(at)
    if at < invitation.invited_at:
        reject("answer recorded before the invitation was sent", "responded_before_invited")
    answered = invitation.responded_at or (at if target.is_response else None)
    return validate_invitation(replace(invitation, status=target, responded_at=answered))

