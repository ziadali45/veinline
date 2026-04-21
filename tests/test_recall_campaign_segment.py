"""Exact segment selection, channel mix, and campaign validation."""

from __future__ import annotations

from fractions import Fraction

import pytest

from conftest import refused
from recall_campaign_helpers import make_campaign, make_candidate, make_mix
from veinline.blood import BloodGroup
from veinline.recall_campaigns import select_segment, validate_campaign


def test_mix_totals_shares_and_planned_cost_exact() -> None:
    mix = make_mix()
    assert mix.total_contacts == 1000
    assert mix.planned_cost_minor == 20_600
    assert [mix.share(channel) for channel in ("sms", "email", "phone", "letter")] == [
        Fraction(2, 5), Fraction(3, 10), Fraction(1, 5), Fraction(1, 10)]
    refused("unknown_channel", lambda: mix.share("fax"))


def test_segment_selects_exact_group_antigens_and_window() -> None:
    candidates = (
        make_candidate("D-2", days_since_last_donation=720),
        make_candidate("D-1", days_since_last_donation=180),
        make_candidate("D-3", days_since_last_donation=400),
        make_candidate("D-4", opted_out=True, deferred=True),
        make_candidate("D-5", deferred=True, blood_group=BloodGroup.A_POS),
        make_candidate("D-6", blood_group=BloodGroup.O_POS),
        make_candidate("D-7", negative_antigens=("K",)),
        make_candidate("D-8", days_since_last_donation=None),
        make_candidate("D-9", days_since_last_donation=179),
        make_candidate("D-10", days_since_last_donation=721),
    )
    result = select_segment(make_campaign(), candidates)
    assert result.selected == ("D-2", "D-3", "D-1")  # most lapsed first
    assert result.considered == 10 and result.selected_count == 3
    assert (result.opted_out, result.deferred, result.wrong_group) == (1, 1, 1)
    assert (result.antigen_mismatch, result.never_donated) == (1, 1)
    assert (result.too_recent, result.too_lapsed) == (1, 1)


def test_segment_ties_break_by_donor_id_and_empty_is_exact() -> None:
    pair = (make_candidate("D-9"), make_candidate("D-2"))
    assert select_segment(make_campaign(), pair).selected == ("D-2", "D-9")
    empty = select_segment(make_campaign(), ())
    assert empty.selected == () and empty.considered == 0


@pytest.mark.parametrize(("changes", "code"), [
    ({"lapsed_min_days": 721}, "lapsed_window_inverted"),
    ({"target_usable_units": 1001}, "target_exceeds_segment"),
    ({"segment_size": 999}, "channel_mix_mismatch"),
    ({"budget_minor": 20_599}, "campaign_over_budget"),
    ({"required_antigens": ("K", "K")}, "duplicate_antigen_requirement"),
    ({"required_antigens": ("Zz",)}, "unknown_antigen"),
    ({"min_response_rate": Fraction(0)}, "implausible_min_response_rate"),
    ({"duration_days": 0}, "duration_days_out_of_range"),
    ({"mix": make_mix(sms_cost_minor=-1)}, "sms_cost_minor_out_of_range"),
])
def test_campaign_validation_refusals(changes: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_campaign(make_campaign(**changes)))


def test_candidate_refusals() -> None:
    campaign = make_campaign()
    refused("duplicate_candidate", lambda: select_segment(
        campaign, (make_candidate("D-1"), make_candidate("D-1"))))
    refused("unknown_antigen", lambda: select_segment(
        campaign, (make_candidate(negative_antigens=("Zz",)),)))
    refused("days_since_last_donation_out_of_range", lambda: select_segment(
        campaign, (make_candidate(days_since_last_donation=-1),)))
