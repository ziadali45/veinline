"""Recruitment campaign and contact-preference persistence.

Split from veinline.recruitment_store; RecruitmentStore composes
this mixin, so callers see one store."""

from __future__ import annotations

from datetime import datetime

from veinline.failures import block
from veinline.records import from_row
from veinline.recruitment import (
    Campaign,
    CampaignStatus,
    ContactChannel,
    ContactPreference,
    InvitationStatus,
    transition_campaign,
    validate_campaign,
    validate_preference,
)
from veinline.repository import Repository
from veinline.timeutil import format_datetime, utc_now

_CAMPAIGN_ACTIONS = {
    CampaignStatus.ACTIVE: "campaign.activated",
    CampaignStatus.COMPLETED: "campaign.completed",
    CampaignStatus.CANCELLED: "campaign.cancelled",
    CampaignStatus.DRAFT: "campaign.draft",
}



_CAMPAIGN_ACTIONS = {
    CampaignStatus.ACTIVE: "campaign.activated",
    CampaignStatus.COMPLETED: "campaign.completed",
    CampaignStatus.CANCELLED: "campaign.cancelled",
    CampaignStatus.DRAFT: "campaign.draft",
}


def _require_active(campaign: Campaign) -> None:
    """Only an active campaign may issue invitations."""
    if campaign.status is not CampaignStatus.ACTIVE:
        block(f"campaign {campaign.campaign_id} is {campaign.status.value}, not active",
              "campaign_not_active")


def _transition_detail(before: CampaignStatus | InvitationStatus,
                       after: CampaignStatus | InvitationStatus) -> str:
    return f"{before.value} -> {after.value}"


def _campaign_detail(campaign: Campaign) -> str:
    group = campaign.blood_group.value if campaign.blood_group else "any group"
    antigens = ",".join(campaign.required_antigens) or "-"
    return (f"{campaign.name}; {campaign.component_type.value} {group} "
            f"negative {antigens}; {campaign.starts_on}..{campaign.ends_on} "
            f"goal {campaign.goal_units}")


class RecruitmentCampaignMixin(Repository):
    """Methods split from RecruitmentStore; composed by it."""

    def add_campaign(self, campaign: Campaign, *, actor: str) -> Campaign:
        """Create a campaign in draft; activation is its own step."""
        checked = validate_campaign(campaign)
        if checked.status is not CampaignStatus.DRAFT:
            block(f"a new campaign starts as draft, not {checked.status.value}",
                  "campaign_must_start_draft")
        with self._write(actor) as creator:
            self._require_new("campaigns", checked.campaign_id, "duplicate_campaign")
            self._insert("campaigns", checked)
            self._audit_event(creator, "campaign.add", checked.campaign_id,
                              _campaign_detail(checked))
        return self.get_campaign(checked.campaign_id)

    def get_campaign(self, campaign_id: str) -> Campaign:
        return self._get("campaigns", campaign_id.strip(), "campaign_not_found", Campaign)

    def _active_campaign(self, campaign_id: str) -> Campaign:
        campaign = self.get_campaign(campaign_id)
        _require_active(campaign)
        return campaign

    def list_campaigns(self, *, status: CampaignStatus | None = None, limit: int = 100,
                       offset: int = 0) -> tuple[Campaign, ...]:
        return self._page("campaigns", {"status": status}, "starts_on, campaign_id", Campaign,
                          limit=limit, offset=offset)

    def transition_campaign(self, campaign_id: str, target: CampaignStatus, *,
                            actor: str) -> Campaign:
        with self._write(actor) as changer:
            current = self.get_campaign(campaign_id)
            moved = transition_campaign(current, target)
            self._update("campaigns", moved.campaign_id, {"status": moved.status.value})
            self._audit_event(changer, _CAMPAIGN_ACTIONS[target], moved.campaign_id,
                              _transition_detail(current.status, moved.status))
        return self.get_campaign(campaign_id)

    def get_preference(self, donor_id: str) -> ContactPreference:
        """The donor's stored preference, or the contactable default."""
        self._store.get_donor(donor_id.strip())
        row = self._query_one("SELECT * FROM contact_preferences WHERE donor_id = ?",
                              (donor_id.strip(),))
        return ContactPreference(donor_id.strip()) if row is None else from_row(
            ContactPreference, row)

    def opt_out(self, donor_id: str, *, actor: str, at: datetime | None = None,
                notes: str = "") -> ContactPreference:
        """Record that the donor wants no recruitment contact at all."""
        current = self.get_preference(donor_id)
        if current.opted_out:
            block(f"donor {current.donor_id} is already opted out", "already_opted_out")
        return self._change_preference(current, opted_out=True, channel=None, at=at,
                                       notes=notes, actor=actor, action="donor.opted_out")

    def opt_in(self, donor_id: str, *, actor: str, at: datetime | None = None,
               channel: ContactChannel | None = None, notes: str = "") -> ContactPreference:
        """Clear an opt-out and optionally set the preferred channel.

        Opting in without a channel keeps the remembered preference;
        naming the channel already preferred while opted in is a
        no-op and refused, like other no-op transitions.
        """
        current = self.get_preference(donor_id)
        preferred = channel if channel is not None else current.preferred_channel
        if not current.opted_out and preferred is current.preferred_channel and not notes:
            block(f"donor {current.donor_id} is already opted in", "already_opted_in")
        return self._change_preference(current, opted_out=False, channel=preferred, at=at,
                                       notes=notes, actor=actor, action="donor.opted_in")

    def _change_preference(self, current: ContactPreference, *, opted_out: bool,
                           channel: ContactChannel | None, at: datetime | None,
                           notes: str, actor: str, action: str) -> ContactPreference:
        """Persist one preference change, keeping unmentioned fields.

        A ``None`` channel keeps the remembered preference, so opting
        out and back in restores the donor's chosen channel.
        """
        preference = ContactPreference(
            current.donor_id, opted_out=opted_out,
            preferred_channel=channel if channel is not None else current.preferred_channel,
            updated_at=at or utc_now(), notes=notes or current.notes)
        checked = validate_preference(preference)
        stored = checked.preferred_channel.value if checked.preferred_channel else None
        with self._write(actor, at=checked.updated_at) as changer:
            self._execute("INSERT INTO contact_preferences"
                " (donor_id, opted_out, preferred_channel, updated_at, notes)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (donor_id) DO UPDATE SET"
                " opted_out = excluded.opted_out,"
                " preferred_channel = excluded.preferred_channel,"
                " updated_at = excluded.updated_at, notes = excluded.notes",
                (checked.donor_id, int(checked.opted_out), stored,
                 format_datetime(checked.updated_at) if checked.updated_at else None,
                 checked.notes))
            detail = f"opted {'out' if checked.opted_out else 'in'}"
            if stored:
                detail += f"; preferred {stored}"
            self._audit_event(changer, action, checked.donor_id, detail)
        return self.get_preference(checked.donor_id)
