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
from datetime import date

from veinline.blood import BloodGroup, ComponentType
from veinline.failures import reject
from veinline.orders import normalise_antigens
from veinline.phenotypes import ANTIGEN_ORDER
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
