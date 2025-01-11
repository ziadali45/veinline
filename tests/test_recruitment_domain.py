"""Campaign validation and lifecycle guards."""

from __future__ import annotations

from datetime import date

from conftest import refused
from recruitment_helpers import make_campaign
from veinline.blood import BloodGroup, ComponentType
from veinline.recruitment import CampaignStatus, transition_campaign, validate_campaign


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
