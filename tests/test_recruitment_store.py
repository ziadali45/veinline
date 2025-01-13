"""Campaign and contact-preference persistence, audit, and guards."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import ACTOR, NOW, TODAY, make_donor, refused, seed_donation
from recruitment_helpers import make_campaign
from veinline.blood import BloodGroup
from veinline.phenotype_store import PhenotypeStore
from veinline.phenotypes import DonorPhenotype
from veinline.recruitment import CampaignStatus, ContactChannel, InvitationStatus
from veinline.recruitment_store import RecruitmentStore
from veinline.store import Store

AT = datetime(2027, 1, 5, 9, 30, tzinfo=timezone.utc)


@pytest.fixture()
def recruitment(store: Store) -> RecruitmentStore:
    store.add_donor(make_donor("D-1"), actor=ACTOR, today=TODAY)
    store.add_donor(make_donor("D-2", BloodGroup.A_POS), actor=ACTOR, today=TODAY)
    return RecruitmentStore(store)


def active_campaign(recruitment: RecruitmentStore, **changes: object) -> str:
    campaign = recruitment.add_campaign(make_campaign(**changes), actor=ACTOR)
    recruitment.transition_campaign(campaign.campaign_id, CampaignStatus.ACTIVE,
                                    actor=ACTOR)
    return campaign.campaign_id


def test_add_get_list_campaign_round_trip(recruitment: RecruitmentStore,
                                          store: Store) -> None:
    added = recruitment.add_campaign(
        make_campaign(required_antigens=("K", "c"), notes="winter"), actor=ACTOR)
    assert added == make_campaign(required_antigens=("c", "K"), notes="winter")
    assert recruitment.get_campaign(" CAMP-1 ") == added
    recruitment.add_campaign(make_campaign("CAMP-2", blood_group=None), actor=ACTOR)
    assert [c.campaign_id for c in recruitment.list_campaigns()] == ["CAMP-1", "CAMP-2"]
    assert recruitment.list_campaigns(status=CampaignStatus.ACTIVE) == ()
    assert [c.campaign_id for c in recruitment.list_campaigns(limit=1, offset=1)] == ["CAMP-2"]
    trail = store.audit_trail("campaign", "CAMP-1")
    assert [(row["actor"], row["action"]) for row in trail] == [(ACTOR, "campaign.add")]
    assert "red_cells O- negative c,K" in trail[0]["detail"]
    assert "goal 40" in trail[0]["detail"]


def test_add_campaign_refusals(recruitment: RecruitmentStore) -> None:
    recruitment.add_campaign(make_campaign(), actor=ACTOR)
    refused("duplicate_campaign",
            lambda: recruitment.add_campaign(make_campaign(), actor=ACTOR))
    refused("campaign_must_start_draft", lambda: recruitment.add_campaign(
        make_campaign("CAMP-2", status=CampaignStatus.ACTIVE), actor=ACTOR))
    refused("blank_actor",
            lambda: recruitment.add_campaign(make_campaign("CAMP-3"), actor=" "))
    refused("campaign_not_found", lambda: recruitment.get_campaign("CAMP-404"))
    refused("bad_page", lambda: recruitment.list_campaigns(limit=0))


def test_campaign_status_transitions_audited(recruitment: RecruitmentStore,
                                             store: Store) -> None:
    recruitment.add_campaign(make_campaign(), actor=ACTOR)
    refused("invalid_campaign_transition", lambda: recruitment.transition_campaign(
        "CAMP-1", CampaignStatus.COMPLETED, actor=ACTOR))
    active = recruitment.transition_campaign("CAMP-1", CampaignStatus.ACTIVE, actor=ACTOR)
    assert active.status is CampaignStatus.ACTIVE
    assert [c.campaign_id for c in recruitment.list_campaigns(
        status=CampaignStatus.ACTIVE)] == ["CAMP-1"]
    done = recruitment.transition_campaign("CAMP-1", CampaignStatus.COMPLETED, actor=ACTOR)
    assert done.status.is_terminal
    refused("invalid_campaign_transition", lambda: recruitment.transition_campaign(
        "CAMP-1", CampaignStatus.CANCELLED, actor=ACTOR))
    refused("campaign_not_found", lambda: recruitment.transition_campaign(
        "CAMP-404", CampaignStatus.ACTIVE, actor=ACTOR))
    actions = [row["action"] for row in store.audit_trail("campaign", "CAMP-1")]
    assert actions == ["campaign.add", "campaign.activated", "campaign.completed"]


def test_preference_default_and_opt_out_in(recruitment: RecruitmentStore,
                                           store: Store) -> None:
    default = recruitment.get_preference("D-1")
    assert not default.opted_out and default.preferred_channel is None
    assert default.updated_at is None
    out = recruitment.opt_out("D-1", actor=ACTOR, at=NOW, notes="asked at session")
    assert out.opted_out and out.updated_at == NOW and out.notes == "asked at session"
    refused("already_opted_out", lambda: recruitment.opt_out("D-1", actor=ACTOR, at=NOW))
    back = recruitment.opt_in("D-1", actor=ACTOR, at=NOW + timedelta(days=30),
                              channel=ContactChannel.POST)
    assert not back.opted_out and back.preferred_channel is ContactChannel.POST
    assert back.notes == "asked at session"
    refused("already_opted_in", lambda: recruitment.opt_in("D-1", actor=ACTOR, at=NOW))
    refused("already_opted_in", lambda: recruitment.opt_in(
        "D-1", actor=ACTOR, at=NOW, channel=ContactChannel.POST))
    changed = recruitment.opt_in("D-1", actor=ACTOR, at=NOW, channel=ContactChannel.SMS)
    assert changed.preferred_channel is ContactChannel.SMS
    # Opting out remembers the channel; opting back in restores it.
    recruitment.opt_out("D-1", actor=ACTOR, at=NOW)
    restored = recruitment.opt_in("D-1", actor=ACTOR, at=NOW)
    assert restored.preferred_channel is ContactChannel.SMS
    actions = [row["action"] for row in store.audit_trail("donor", "D-1")
               if row["action"].startswith("donor.opt")]
    assert actions == ["donor.opted_out", "donor.opted_in", "donor.opted_in",
                       "donor.opted_out", "donor.opted_in"]


def test_preference_unknown_donor_and_actor(recruitment: RecruitmentStore) -> None:
    refused("donor_not_found", lambda: recruitment.get_preference("D-404"))
    refused("donor_not_found", lambda: recruitment.opt_out("D-404", actor=ACTOR, at=NOW))
    refused("blank_actor", lambda: recruitment.opt_out("D-1", actor="", at=NOW))
    assert not recruitment.get_preference("D-1").opted_out


def test_invite_and_respond_funnel(recruitment: RecruitmentStore, store: Store) -> None:
    campaign_id = active_campaign(recruitment)
    invitation = recruitment.invite(campaign_id, "D-1", actor=ACTOR, at=AT)
    assert invitation.status is InvitationStatus.INVITED
    assert invitation.channel is ContactChannel.EMAIL and invitation.invited_at == AT
    refused("duplicate_invitation",
            lambda: recruitment.invite(campaign_id, "D-1", actor=ACTOR, at=AT))
    booked = recruitment.respond(campaign_id, "D-1", InvitationStatus.BOOKED,
                                 actor=ACTOR, at=AT + timedelta(hours=2))
    assert booked.responded_at == AT + timedelta(hours=2)
    donated = recruitment.respond(campaign_id, "D-1", InvitationStatus.DONATED,
                                  actor=ACTOR, at=AT + timedelta(days=4))
    assert donated.responded_at == AT + timedelta(hours=2)
    assert recruitment.list_invitations(campaign_id=campaign_id) == (donated,)
    assert recruitment.list_invitations(donor_id="D-2") == ()
    assert recruitment.list_invitations(status=InvitationStatus.DONATED) == (donated,)
    actions = [row["action"] for row in store.audit_trail("invitation", "CAMP-1/D-1")]
    assert actions == ["invitation.invited", "invitation.booked", "invitation.donated"]
    refused("invitation_not_found", lambda: recruitment.get_invitation(campaign_id, "D-2"))
    refused("invalid_invitation_transition", lambda: recruitment.respond(
        campaign_id, "D-1", InvitationStatus.BOOKED, actor=ACTOR, at=AT))


def test_invite_refusals(recruitment: RecruitmentStore, store: Store) -> None:
    draft = recruitment.add_campaign(make_campaign("CAMP-D"), actor=ACTOR)
    refused("campaign_not_active",
            lambda: recruitment.invite(draft.campaign_id, "D-1", actor=ACTOR, at=AT))
    campaign_id = active_campaign(recruitment)
    refused("campaign_not_found",
            lambda: recruitment.invite("CAMP-404", "D-1", actor=ACTOR, at=AT))
    refused("donor_not_found",
            lambda: recruitment.invite(campaign_id, "D-404", actor=ACTOR, at=AT))
    refused("blood_group_mismatch",
            lambda: recruitment.invite(campaign_id, "D-2", actor=ACTOR, at=AT))
    refused("campaign_window_closed", lambda: recruitment.invite(
        campaign_id, "D-1", actor=ACTOR, at=datetime(2027, 2, 1, tzinfo=timezone.utc)))
    recruitment.opt_out("D-1", actor=ACTOR, at=NOW)
    refused("donor_opted_out",
            lambda: recruitment.invite(campaign_id, "D-1", actor=ACTOR, at=AT))
    recruitment.opt_in("D-1", actor=ACTOR, at=NOW, channel=ContactChannel.POST)
    refused("channel_not_preferred", lambda: recruitment.invite(
        campaign_id, "D-1", actor=ACTOR, at=AT, channel=ContactChannel.SMS))
    postal = recruitment.invite(campaign_id, "D-1", actor=ACTOR, at=AT)
    assert postal.channel is ContactChannel.POST
    assert store.scalar("SELECT COUNT(*) FROM invitations") == 1


def test_invite_interval_and_phenotype(recruitment: RecruitmentStore,
                                       store: Store) -> None:
    seed_donation(store, "DON-1", donor_id="D-1",
                  collected_at=datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc))
    campaign_id = active_campaign(recruitment)
    refused("whole_blood_interval_not_met",
            lambda: recruitment.invite(campaign_id, "D-1", actor=ACTOR, at=AT))
    # Assessed for a March attendance the interval is met, so the
    # donor can be invited ahead during the January window.
    invited = recruitment.invite(campaign_id, "D-1", actor=ACTOR, at=AT,
                                 on=date(2027, 3, 15))
    assert invited.status is InvitationStatus.INVITED
    rare_id = active_campaign(recruitment, campaign_id="CAMP-R",
                              required_antigens=("K",))
    refused("phenotype_not_recorded",
            lambda: recruitment.invite(rare_id, "D-1", actor=ACTOR, at=AT,
                                       on=date(2027, 3, 15)))
    PhenotypeStore(store).record_phenotype(
        DonorPhenotype("D-1", ("K",), ("c",), NOW), actor=ACTOR)
    assert recruitment.invite(rare_id, "D-1", actor=ACTOR, at=AT,
                              on=date(2027, 3, 15)).donor_id == "D-1"


def test_respond_cancelled_campaign_and_progress(recruitment: RecruitmentStore,
                                                  store: Store) -> None:
    store.add_donor(make_donor("D-3"), actor=ACTOR, today=TODAY)
    campaign_id = active_campaign(recruitment, goal_units=2)
    for donor_id in ("D-1", "D-3"):
        recruitment.invite(campaign_id, donor_id, actor=ACTOR, at=AT)
    recruitment.respond(campaign_id, "D-1", InvitationStatus.BOOKED, actor=ACTOR, at=AT)
    recruitment.respond(campaign_id, "D-1", InvitationStatus.DONATED, actor=ACTOR, at=AT)
    recruitment.respond(campaign_id, "D-3", InvitationStatus.DECLINED, actor=ACTOR, at=AT)
    progress = recruitment.progress(campaign_id)
    assert (progress.invited, progress.responded, progress.booked,
            progress.donated, progress.declined) == (2, 2, 1, 1, 1)
    assert progress.response_rate == Fraction(1) and progress.booking_rate == Fraction(1, 2)
    assert progress.goal_fraction == Fraction(1, 2) and progress.shortfall == 1
    refused("campaign_not_found", lambda: recruitment.progress("CAMP-404"))
    recruitment.transition_campaign(campaign_id, CampaignStatus.CANCELLED, actor=ACTOR)
    refused("campaign_cancelled", lambda: recruitment.respond(
        campaign_id, "D-3", InvitationStatus.BOOKED, actor=ACTOR, at=AT))


def seed_pool(recruitment: RecruitmentStore, store: Store) -> None:
    """O- pool around D-1: opted out, recent, postal, deferred donors."""
    for donor_id in ("D-3", "D-4", "D-5"):
        store.add_donor(make_donor(donor_id), actor=ACTOR, today=TODAY)
    store.add_donor(replace(make_donor("D-6"), deferred_until=date(2027, 3, 1),
                            deferral_reason="travel"), actor=ACTOR, today=TODAY)
    recruitment.opt_out("D-3", actor=ACTOR, at=NOW)
    recruitment.opt_in("D-5", actor=ACTOR, at=NOW, channel=ContactChannel.POST)
    seed_donation(store, "DON-4", donor_id="D-4",
                  collected_at=datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc))
    seed_donation(store, "DON-1", donor_id="D-1",
                  collected_at=datetime(2026, 6, 1, 9, 30, tzinfo=timezone.utc))


def test_select_candidates_excludes_and_channels(recruitment: RecruitmentStore,
                                                 store: Store) -> None:
    seed_pool(recruitment, store)
    campaign = recruitment.add_campaign(make_campaign(), actor=ACTOR)
    # Draft preview, assessed on the campaign's first day by default:
    # D-2 wrong group, D-3 opted out, D-4 inside the interval on
    # 2027-01-04, D-6 deferred; D-5 keeps their postal preference.
    candidates = recruitment.select_candidates(campaign.campaign_id,
                                               channel=ContactChannel.SMS)
    assert [(c.donor_id, c.channel, c.last_donation_on) for c in candidates] == [
        ("D-1", ContactChannel.SMS, date(2026, 6, 1)),
        ("D-5", ContactChannel.POST, None)]
    assert [c.donor_id for c in recruitment.select_candidates(
        campaign.campaign_id, limit=1, offset=1)] == ["D-5"]
    later = recruitment.select_candidates(campaign.campaign_id, on=date(2027, 3, 15))
    assert [c.donor_id for c in later] == ["D-1", "D-4", "D-5", "D-6"]
    refused("bad_page", lambda: recruitment.select_candidates(
        campaign.campaign_id, limit=0))
    refused("campaign_not_found",
            lambda: recruitment.select_candidates("CAMP-404"))


def test_select_candidates_phenotype_and_closed(recruitment: RecruitmentStore,
                                                store: Store) -> None:
    seed_pool(recruitment, store)
    PhenotypeStore(store).record_phenotype(
        DonorPhenotype("D-1", ("K",), ("c",), NOW), actor=ACTOR)
    PhenotypeStore(store).record_phenotype(
        DonorPhenotype("D-5", ("c",), ("K",), NOW), actor=ACTOR)
    campaign_id = active_campaign(recruitment, required_antigens=("K",))
    assert [c.donor_id for c in recruitment.select_candidates(campaign_id)] == ["D-1"]
    recruitment.transition_campaign(campaign_id, CampaignStatus.COMPLETED, actor=ACTOR)
    refused("campaign_closed", lambda: recruitment.select_candidates(campaign_id))


def test_invite_selected_pool_and_shortfall(recruitment: RecruitmentStore,
                                            store: Store) -> None:
    seed_pool(recruitment, store)
    draft = recruitment.add_campaign(make_campaign("CAMP-D"), actor=ACTOR)
    refused("campaign_not_active", lambda: recruitment.invite_selected(
        draft.campaign_id, 2, actor=ACTOR, at=AT))
    campaign_id = active_campaign(recruitment)
    refused("select_count_out_of_range", lambda: recruitment.invite_selected(
        campaign_id, 0, actor=ACTOR, at=AT))
    invited = recruitment.invite_selected(campaign_id, 5, actor=ACTOR, at=AT,
                                          channel=ContactChannel.SMS)
    assert [(i.donor_id, i.channel) for i in invited] == [
        ("D-1", ContactChannel.SMS), ("D-5", ContactChannel.POST)]
    # Already-invited donors leave the pool; nobody is invited twice.
    assert recruitment.invite_selected(campaign_id, 5, actor=ACTOR, at=AT) == ()
    assert store.scalar("SELECT COUNT(*) FROM invitations") == 2
    progress = recruitment.progress(campaign_id)
    assert progress.invited == 2 and progress.responded == 0
