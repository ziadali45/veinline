"""Campaign, invitation, and contact-preference domain guards."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

from conftest import NOW, make_donor, refused
from recruitment_helpers import make_campaign, make_invitation
from veinline.blood import BloodGroup, ComponentType
from veinline.recruitment import (
    CampaignStatus,
    ContactChannel,
    ContactPreference,
    InvitationStatus,
    campaign_progress,
    candidate_refusal,
    channel_for,
    respond_invitation,
    transition_campaign,
    validate_campaign,
    validate_invitation,
    validate_preference,
)


def test_validate_campaign_normalises() -> None:
    checked = validate_campaign(make_campaign(
        " CAMP-9 ", name="  Winter drive ", required_antigens=("K", "c"),
        notes="  hospital request "))
    assert checked.campaign_id == "CAMP-9" and checked.name == "Winter drive"
    # Antigens come back in clinical reporting order, not input order.
    assert checked.required_antigens == ("c", "K")
    assert checked.notes == "hospital request" and checked.status is CampaignStatus.DRAFT


def test_validate_campaign_refusals() -> None:
    refused("invalid_campaign_id", lambda: validate_campaign(make_campaign("CAMP 1")))
    refused("blank_campaign_name", lambda: validate_campaign(make_campaign(name="  ")))
    refused("unknown_antigen",
            lambda: validate_campaign(make_campaign(required_antigens=("Zz",))))
    refused("duplicate_antigen_requirement",
            lambda: validate_campaign(make_campaign(required_antigens=("K", "K"))))
    refused("antigen_target_not_red_cells", lambda: validate_campaign(make_campaign(
        component_type=ComponentType.PLASMA, required_antigens=("K",))))
    refused("bad_campaign_window", lambda: validate_campaign(make_campaign(
        starts_on=date(2027, 2, 1), ends_on=date(2027, 1, 31))))
    refused("campaign_window_too_long", lambda: validate_campaign(make_campaign(
        starts_on=date(2027, 1, 1), ends_on=date(2028, 1, 2))))
    refused("goal_units_out_of_range", lambda: validate_campaign(make_campaign(goal_units=0)))
    refused("goal_units_out_of_range",
            lambda: validate_campaign(make_campaign(goal_units=100_001)))


def test_campaign_any_group_and_whole_blood_antigens() -> None:
    checked = validate_campaign(make_campaign(
        blood_group=None, component_type=ComponentType.WHOLE_BLOOD,
        required_antigens=("Fya",), goal_units=1,
        starts_on=date(2027, 1, 1), ends_on=date(2027, 12, 31)))
    assert checked.blood_group is None and checked.required_antigens == ("Fya",)
    assert BloodGroup.O_NEG.value == "O-"


def test_campaign_transitions() -> None:
    draft = make_campaign()
    active = transition_campaign(draft, CampaignStatus.ACTIVE)
    assert active.status is CampaignStatus.ACTIVE and not active.status.is_terminal
    completed = transition_campaign(active, CampaignStatus.COMPLETED)
    assert completed.status.is_terminal
    cancelled = transition_campaign(draft, CampaignStatus.CANCELLED)
    assert cancelled.status is CampaignStatus.CANCELLED
    refused("invalid_campaign_transition",
            lambda: transition_campaign(draft, CampaignStatus.COMPLETED))
    refused("invalid_campaign_transition",
            lambda: transition_campaign(active, CampaignStatus.DRAFT))
    refused("invalid_campaign_transition",
            lambda: transition_campaign(completed, CampaignStatus.ACTIVE))
    refused("invalid_campaign_transition",
            lambda: transition_campaign(cancelled, CampaignStatus.ACTIVE))
    refused("invalid_campaign_transition",
            lambda: transition_campaign(active, CampaignStatus.ACTIVE))


def test_invitation_funnel_stamps_first_answer_only() -> None:
    invited = make_invitation()
    answered_at = NOW + timedelta(hours=2)
    responded = respond_invitation(invited, InvitationStatus.RESPONDED, at=answered_at)
    assert responded.responded_at == answered_at and not responded.status.is_terminal
    booked = respond_invitation(responded, InvitationStatus.BOOKED,
                                at=NOW + timedelta(hours=3))
    assert booked.responded_at == answered_at
    donated = respond_invitation(booked, InvitationStatus.DONATED,
                                 at=NOW + timedelta(days=6))
    assert donated.status.is_terminal and donated.responded_at == answered_at
    direct = respond_invitation(invited, InvitationStatus.BOOKED, at=answered_at)
    assert direct.responded_at == answered_at
    silent = respond_invitation(invited, InvitationStatus.NO_RESPONSE,
                                at=NOW + timedelta(days=14))
    assert silent.responded_at is None and silent.status.is_terminal
    declined = respond_invitation(booked, InvitationStatus.DECLINED,
                                  at=NOW + timedelta(days=1))
    assert declined.responded_at == answered_at


def test_invitation_transition_refusals() -> None:
    invited = make_invitation()
    refused("invalid_invitation_transition",
            lambda: respond_invitation(invited, InvitationStatus.DONATED, at=NOW))
    refused("invalid_invitation_transition",
            lambda: respond_invitation(invited, InvitationStatus.INVITED, at=NOW))
    donated = make_invitation(status=InvitationStatus.DONATED, responded_at=NOW)
    refused("invalid_invitation_transition",
            lambda: respond_invitation(donated, InvitationStatus.BOOKED, at=NOW))
    refused("responded_before_invited", lambda: respond_invitation(
        invited, InvitationStatus.RESPONDED, at=NOW - timedelta(minutes=1)))
    refused("naive_datetime", lambda: respond_invitation(
        invited, InvitationStatus.RESPONDED, at=datetime(2027, 1, 4, 10, 0)))


def test_validate_invitation_timing() -> None:
    checked = validate_invitation(make_invitation(notes="  called twice "))
    assert checked.notes == "called twice"
    refused("response_without_time", lambda: validate_invitation(
        make_invitation(status=InvitationStatus.BOOKED)))
    refused("response_time_without_response", lambda: validate_invitation(
        make_invitation(responded_at=NOW)))
    refused("response_time_without_response", lambda: validate_invitation(
        make_invitation(status=InvitationStatus.NO_RESPONSE, responded_at=NOW)))
    refused("responded_before_invited", lambda: validate_invitation(make_invitation(
        status=InvitationStatus.DECLINED, responded_at=NOW - timedelta(hours=1))))
    refused("invalid_donor_id", lambda: validate_invitation(make_invitation("D 1")))
    naive = datetime(2027, 1, 4, 9, 30, tzinfo=timezone.utc).replace(tzinfo=None)
    refused("naive_datetime", lambda: validate_invitation(make_invitation(invited_at=naive)))


def test_contact_preference_and_channel_choice() -> None:
    default = validate_preference(ContactPreference(" D-1 "))
    assert default.donor_id == "D-1" and not default.opted_out
    assert channel_for(default, None) is ContactChannel.EMAIL
    assert channel_for(default, ContactChannel.SMS) is ContactChannel.SMS
    postal = ContactPreference("D-1", preferred_channel=ContactChannel.POST, updated_at=NOW)
    assert channel_for(postal, None) is ContactChannel.POST
    assert channel_for(postal, ContactChannel.POST) is ContactChannel.POST
    refused("channel_not_preferred", lambda: channel_for(postal, ContactChannel.SMS))
    refused("invalid_donor_id", lambda: validate_preference(ContactPreference("")))
    refused("naive_datetime", lambda: validate_preference(
        ContactPreference("D-1", updated_at=datetime(2027, 1, 4))))


ON = date(2027, 1, 10)


def test_candidate_refusal_consent_target_and_phenotype() -> None:
    campaign = make_campaign(required_antigens=("K", "c"))
    donor = make_donor()
    assert candidate_refusal(campaign, donor, on=ON, negative_antigens=("c", "K", "E")) is None
    # Consent outranks every other reason.
    assert candidate_refusal(campaign, make_donor(group=BloodGroup.A_POS), on=ON,
                             opted_out=True) == "donor_opted_out"
    assert candidate_refusal(campaign, make_donor(group=BloodGroup.O_POS), on=ON,
                             negative_antigens=("c", "K")) == "blood_group_mismatch"
    assert candidate_refusal(campaign, donor, on=ON) == "phenotype_not_recorded"
    assert candidate_refusal(campaign, donor, on=ON,
                             negative_antigens=("K",)) == "antigen_not_negative"
    any_group = make_campaign(blood_group=None)
    assert candidate_refusal(any_group, make_donor(group=BloodGroup.AB_POS), on=ON) is None


def test_candidate_refusal_deferral_and_age() -> None:
    campaign = make_campaign()
    donor = make_donor()
    assert candidate_refusal(campaign, replace(donor, permanently_deferred=True),
                             on=ON) == "permanently_deferred"
    deferred = replace(donor, deferred_until=date(2027, 2, 1), deferral_reason="travel")
    assert candidate_refusal(campaign, deferred, on=ON) == "temporarily_deferred"
    # The deferral lifts on its own date.
    assert candidate_refusal(campaign, deferred, on=date(2027, 2, 1)) is None
    young = make_donor(date_of_birth=date(2010, 6, 1))
    assert candidate_refusal(campaign, young, on=ON) == "under_minimum_age"
    old = make_donor(date_of_birth=date(1950, 6, 1))
    assert candidate_refusal(campaign, old, on=ON) == "over_maximum_age"


def test_candidate_refusal_intervals_by_component() -> None:
    donor = make_donor()
    recent = ON - timedelta(days=30)
    assert candidate_refusal(make_campaign(), donor, on=ON,
                             last_whole_blood_on=recent) == "whole_blood_interval_not_met"
    # Exactly 84 days later the whole-blood interval is met.
    assert candidate_refusal(make_campaign(), donor, on=ON,
                             last_whole_blood_on=ON - timedelta(days=84)) is None
    platelets = make_campaign(component_type=ComponentType.PLATELETS, blood_group=None)
    assert candidate_refusal(platelets, donor, on=ON,
                             last_platelet_on=ON - timedelta(days=13),
                             platelet_donations_last_year=3) == "platelet_interval_not_met"
    assert candidate_refusal(platelets, donor, on=ON,
                             last_platelet_on=ON - timedelta(days=14),
                             platelet_donations_last_year=23) is None
    assert candidate_refusal(platelets, donor, on=ON,
                             platelet_donations_last_year=24) == "platelet_annual_limit_reached"
    # A recent whole-blood donation does not block a platelet campaign,
    # and a plasma campaign keeps the conservative whole-blood interval.
    assert candidate_refusal(platelets, donor, on=ON, last_whole_blood_on=recent) is None
    plasma = make_campaign(component_type=ComponentType.PLASMA, blood_group=None)
    assert candidate_refusal(plasma, donor, on=ON,
                             last_whole_blood_on=recent) == "whole_blood_interval_not_met"


def test_campaign_progress_funnel_and_exact_rates() -> None:
    campaign = make_campaign(goal_units=4)
    statuses = [InvitationStatus.DONATED, InvitationStatus.DONATED, InvitationStatus.BOOKED,
                InvitationStatus.RESPONDED, InvitationStatus.DECLINED,
                InvitationStatus.NO_RESPONSE, InvitationStatus.INVITED,
                InvitationStatus.INVITED]
    progress = campaign_progress(campaign, statuses)
    assert (progress.invited, progress.responded, progress.booked, progress.donated) == \
        (8, 5, 3, 2)
    assert (progress.declined, progress.no_response) == (1, 1)
    assert progress.response_rate == Fraction(5, 8)
    assert progress.booking_rate == Fraction(3, 5)
    assert progress.donation_rate == Fraction(2, 3)
    assert progress.goal_fraction == Fraction(1, 2)
    assert progress.shortfall == 2 and not progress.goal_met


def test_campaign_progress_empty_and_goal_met() -> None:
    empty = campaign_progress(make_campaign(goal_units=2), [])
    assert empty.invited == 0 and empty.response_rate is None
    assert empty.booking_rate is None and empty.donation_rate is None
    assert empty.goal_fraction == Fraction(0) and empty.shortfall == 2
    met = campaign_progress(make_campaign(goal_units=2),
                            [InvitationStatus.DONATED] * 3)
    assert met.goal_met and met.shortfall == 0 and met.goal_fraction == Fraction(3, 2)
