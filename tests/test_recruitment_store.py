"""Campaign and contact-preference persistence, audit, and guards."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import ACTOR, NOW, TODAY, make_donor, refused
from recruitment_helpers import make_campaign
from veinline.blood import BloodGroup
from veinline.recruitment import CampaignStatus, ContactChannel
from veinline.recruitment_store import RecruitmentStore
from veinline.store import Store


@pytest.fixture()
def recruitment(store: Store) -> RecruitmentStore:
    store.add_donor(make_donor("D-1"), actor=ACTOR, today=TODAY)
    store.add_donor(make_donor("D-2", BloodGroup.A_POS), actor=ACTOR, today=TODAY)
    return RecruitmentStore(store)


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
