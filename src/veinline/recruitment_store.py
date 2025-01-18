"""Persistence for recruitment campaigns, invitations, preferences.

Selection and single invitations share one eligibility path: the
domain ``candidate_refusal`` decides, fed by the donor row, their
contact preference, their typed antigen-negatives, and their real
donation history, so a donor selection would skip can never be
invited by hand either. Every mutation carries an actor and writes
its audit row in the same transaction.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from veinline.donation_store import PLATELET_WINDOW_DAYS, DonationStore, HistoryFacts
from veinline.donations import DONATION_TYPE_POLICIES, IntervalKind
from veinline.donors import Donor
from veinline.failures import block, missing
from veinline.records import from_row
from veinline.recruitment import (
    Campaign,
    CampaignProgress,
    CampaignStatus,
    ContactChannel,
    ContactPreference,
    Invitation,
    InvitationStatus,
    RecruitmentCandidate,
    campaign_progress,
    candidate_refusal,
    channel_for,
    respond_invitation,
    transition_campaign,
    validate_campaign,
    validate_invitation,
    validate_preference,
)
from veinline.repository import Repository
from veinline.timeutil import format_datetime, utc_now
from veinline.validation import require_int_range, validate_page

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


def _refusal_with_facts(campaign: Campaign, donor: Donor, *, preference: ContactPreference,
                        negatives: tuple[str, ...] | None, facts: HistoryFacts,
                        on: date) -> str | None:
    """The one store-side spelling of the domain refusal inputs."""
    return candidate_refusal(
        campaign, donor, on=on, opted_out=preference.opted_out, negative_antigens=negatives,
        last_whole_blood_on=facts.last_whole_blood_on,
        last_platelet_on=facts.last_platelet_on,
        platelet_donations_last_year=facts.platelet_donations_last_year)


class RecruitmentStore(Repository):
    """Campaigns, invitations, and contact preferences over one store."""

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

    def invite(self, campaign_id: str, donor_id: str, *, actor: str,
               channel: ContactChannel | None = None, at: datetime | None = None,
               on: date | None = None, notes: str = "") -> Invitation:
        """Invite one donor, refusing anyone selection would skip.

        Eligibility is assessed on ``on`` (default the invitation
        date), so donors who become interval-eligible during the
        campaign window can be invited ahead for it. Opt-out and a
        conflicting channel refuse with exit-1 codes of their own.
        """
        invited_at = at or utc_now()
        with self._write(actor, at=invited_at) as inviter:
            campaign = self._active_campaign(campaign_id)
            if invited_at.date() > campaign.ends_on:
                block(f"campaign {campaign.campaign_id} window ended {campaign.ends_on}",
                      "campaign_window_closed")
            donor = self._store.get_donor(donor_id.strip())
            preference = self.get_preference(donor.donor_id)
            chosen = channel_for(preference, channel)
            if self._exists("SELECT 1 FROM invitations WHERE campaign_id = ?"
                            " AND donor_id = ?", (campaign.campaign_id, donor.donor_id)):
                block(f"donor {donor.donor_id} is already invited to "
                      f"{campaign.campaign_id}", "duplicate_invitation")
            refusal = self._refusal(campaign, donor, preference, on or invited_at.date())
            if refusal is not None:
                block(f"donor {donor.donor_id} cannot be invited to "
                      f"{campaign.campaign_id}: {refusal}", refusal)
            invitation = validate_invitation(Invitation(
                campaign.campaign_id, donor.donor_id, chosen, InvitationStatus.INVITED,
                invited_at, notes=notes))
            self._insert("invitations", invitation)
            self._audit_event(inviter, "invitation.invited",
                              f"{campaign.campaign_id}/{donor.donor_id}",
                              f"via {chosen.value}")
        return self.get_invitation(campaign_id, donor_id)

    def get_invitation(self, campaign_id: str, donor_id: str) -> Invitation:
        row = self._query_one(
            "SELECT * FROM invitations WHERE campaign_id = ? AND donor_id = ?",
            (campaign_id.strip(), donor_id.strip()))
        if row is None:
            missing(f"donor {donor_id.strip()} has no invitation to {campaign_id.strip()}",
                    "invitation_not_found")
        return from_row(Invitation, row)

    def list_invitations(self, *, campaign_id: str | None = None,
                         donor_id: str | None = None,
                         status: InvitationStatus | None = None, limit: int = 100,
                         offset: int = 0) -> tuple[Invitation, ...]:
        filters: dict[str, object] = {"campaign_id": campaign_id, "donor_id": donor_id,
                                      "status": status}
        return self._page("invitations", filters, "campaign_id, donor_id", Invitation,
                          limit=limit, offset=offset)

    def respond(self, campaign_id: str, donor_id: str, target: InvitationStatus, *,
                actor: str, at: datetime | None = None) -> Invitation:
        """Record a donor's answer, booking, donation, or silence."""
        answered_at = at or utc_now()
        with self._write(actor, at=answered_at) as recorder:
            campaign = self.get_campaign(campaign_id)
            if campaign.status is CampaignStatus.CANCELLED:
                block(f"campaign {campaign.campaign_id} is cancelled", "campaign_cancelled")
            current = self.get_invitation(campaign_id, donor_id)
            moved = respond_invitation(current, target, at=answered_at)
            self._execute("UPDATE invitations SET status = ?, responded_at = ?"
                " WHERE campaign_id = ? AND donor_id = ?",
                (moved.status.value,
                 format_datetime(moved.responded_at) if moved.responded_at else None,
                 moved.campaign_id, moved.donor_id))
            self._audit_event(recorder, f"invitation.{moved.status.value}",
                              f"{moved.campaign_id}/{moved.donor_id}",
                              _transition_detail(current.status, moved.status))
        return self.get_invitation(campaign_id, donor_id)

    def progress(self, campaign_id: str) -> CampaignProgress:
        """The campaign funnel, grouped in SQL and folded exactly."""
        campaign = self.get_campaign(campaign_id)
        rows = self._query("SELECT status, COUNT(*) AS n FROM invitations"
                           " WHERE campaign_id = ? GROUP BY status", (campaign.campaign_id,))
        statuses = [InvitationStatus.parse(str(row["status"]))
                    for row in rows for _ in range(int(row["n"]))]
        return campaign_progress(campaign, statuses)

    def select_candidates(self, campaign_id: str, *, on: date | None = None,
                          channel: ContactChannel | None = None, limit: int = 100,
                          offset: int = 0) -> tuple[RecruitmentCandidate, ...]:
        """Donors who may be invited, in donor-id order, one page.

        Assessed on ``on`` (default the campaign's first day):
        opted-out, already-invited, deferred, out-of-age-band,
        interval-blocked, wrong-group, and untyped or
        antigen-positive donors are all excluded. A preferred
        channel replaces the ``channel`` default per donor.
        Draft campaigns may be previewed; closed ones may not.
        """
        validate_page(limit, offset)
        campaign = self.get_campaign(campaign_id)
        if campaign.status.is_terminal:
            block(f"campaign {campaign.campaign_id} is {campaign.status.value}",
                  "campaign_closed")
        assessed_on = on or campaign.starts_on
        invited = {str(row["donor_id"]) for row in self._query(
            "SELECT donor_id FROM invitations WHERE campaign_id = ?",
            (campaign.campaign_id,))}
        preferences = {str(row["donor_id"]): from_row(ContactPreference, row)
                       for row in self._query("SELECT * FROM contact_preferences")}
        negatives = self._all_negative_antigens()
        history = self._history_by_donor(assessed_on)
        candidates = []
        donor_rows = self._query("SELECT * FROM donors ORDER BY donor_id")
        for donor in (from_row(Donor, row) for row in donor_rows):
            if donor.donor_id in invited:
                continue
            preference = preferences.get(donor.donor_id, ContactPreference(donor.donor_id))
            facts, last_on = history.get(donor.donor_id, (HistoryFacts(None, None, 0), None))
            refusal = _refusal_with_facts(campaign, donor, preference=preference,
                                          negatives=negatives.get(donor.donor_id), facts=facts,
                                          on=assessed_on)
            if refusal is None:
                chosen = preference.preferred_channel or channel or ContactChannel.EMAIL
                candidates.append(RecruitmentCandidate(donor.donor_id, donor.blood_group,
                                                       chosen, last_on))
        return tuple(candidates[offset:offset + limit])

    def invite_selected(self, campaign_id: str, count: int, *, actor: str,
                        at: datetime | None = None, on: date | None = None,
                        channel: ContactChannel | None = None) -> tuple[Invitation, ...]:
        """Invite up to ``count`` selected donors in one transaction.

        Fewer invitations than ``count`` means the recruitable pool
        ran out; the caller decides whether that shortfall matters.
        """
        require_int_range(count, "select_count", minimum=1, maximum=1000)
        invited_at = at or utc_now()
        with self._write(actor, at=invited_at):
            campaign = self._active_campaign(campaign_id)
            assessed_on = on or campaign.starts_on
            candidates = self.select_candidates(campaign_id, on=assessed_on,
                                                channel=channel, limit=count)
            return tuple(self.invite(campaign_id, candidate.donor_id, actor=actor,
                                     channel=candidate.channel, at=invited_at,
                                     on=assessed_on)
                         for candidate in candidates)

    def _all_negative_antigens(self) -> dict[str, tuple[str, ...]]:
        """Typed negatives per phenotyped donor; absent means untyped."""
        negatives: dict[str, list[str]] = {
            str(row["donor_id"]): [] for row in self._query(
                "SELECT donor_id FROM donor_phenotypes")}
        for row in self._query(
                "SELECT donor_id, antigen FROM donor_phenotype_results"
                " WHERE negative = 1 ORDER BY donor_id, antigen"):
            negatives.setdefault(str(row["donor_id"]), []).append(str(row["antigen"]))
        return {donor_id: tuple(antigens) for donor_id, antigens in negatives.items()}

    def _history_by_donor(self, on: date) -> dict[str, tuple[HistoryFacts, date | None]]:
        """Interval facts and last donation per donor, one grouped query."""
        def types_for(kind: IntervalKind) -> str:
            return json.dumps([t.value for t, p in DONATION_TYPE_POLICIES.items()
                               if p.interval_kind is kind])

        whole, platelet = types_for(IntervalKind.WHOLE_BLOOD), types_for(IntervalKind.PLATELET)
        window_start = (on - timedelta(days=PLATELET_WINDOW_DAYS)).isoformat()
        rows = self._query("SELECT donor_id,"
            " MAX(CASE WHEN donation_type IN (SELECT value FROM json_each(?))"
            " THEN substr(collected_at, 1, 10) END) AS last_whole,"
            " MAX(CASE WHEN donation_type IN (SELECT value FROM json_each(?))"
            " THEN substr(collected_at, 1, 10) END) AS last_platelet,"
            " SUM(CASE WHEN donation_type IN (SELECT value FROM json_each(?))"
            " AND substr(collected_at, 1, 10) > ? THEN 1 ELSE 0 END) AS platelets_year,"
            " MAX(substr(collected_at, 1, 10)) AS last_any"
            " FROM donations WHERE substr(collected_at, 1, 10) <= ? GROUP BY donor_id",
            (whole, platelet, platelet, window_start, on.isoformat()))
        history = {}
        for row in rows:
            facts = HistoryFacts(
                date.fromisoformat(row["last_whole"]) if row["last_whole"] else None,
                date.fromisoformat(row["last_platelet"]) if row["last_platelet"] else None,
                int(row["platelets_year"] or 0))
            last_any = date.fromisoformat(row["last_any"]) if row["last_any"] else None
            history[str(row["donor_id"])] = (facts, last_any)
        return history

    def _refusal(self, campaign: Campaign, donor: Donor, preference: ContactPreference,
                 on: date) -> str | None:
        """Domain refusal fed by phenotype and real donation history."""
        facts = DonationStore(self._store).history_facts(donor.donor_id, on)
        return _refusal_with_facts(campaign, donor, preference=preference,
                                   negatives=self._negative_antigens(donor.donor_id),
                                   facts=facts, on=on)

    def _negative_antigens(self, donor_id: str) -> tuple[str, ...] | None:
        """Typed negatives, or None when the donor has no phenotype."""
        if not self._exists("SELECT 1 FROM donor_phenotypes WHERE donor_id = ?",
                            (donor_id,)):
            return None
        rows = self._query("SELECT antigen FROM donor_phenotype_results"
                           " WHERE donor_id = ? AND negative = 1 ORDER BY antigen", (donor_id,))
        return tuple(str(row["antigen"]) for row in rows)
