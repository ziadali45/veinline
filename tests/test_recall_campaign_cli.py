"""Recall campaign CLI: launch/record/summary exits 0, 1, and 2."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text

LAUNCH = (
    "recall-campaign", "launch", "--id", "RC-1", "--name", "O-neg K-neg winter recall",
    "--group", "O-", "--antigens", "K,Fya", "--lapsed-min-days", "180",
    "--lapsed-max-days", "720", "--segment-size", "1000", "--target-usable", "80",
    "--daily-capacity", "40", "--duration-days", "14", "--budget-minor", "30000",
    "--max-cost-per-usable-minor", "500", "--sms-contacts", "400",
    "--sms-cost-minor", "5", "--email-contacts", "300", "--email-cost-minor", "2",
    "--phone-contacts", "200", "--phone-cost-minor", "50", "--letter-contacts", "100",
    "--letter-cost-minor", "80", "--at", "2026-12-26T09:00")
RECORD = (
    "recall-campaign", "record", "RC-1", "--id", "OUT-1", "--day", "1",
    "--contacted", "250", "--responses", "75", "--bookings", "50",
    "--donations", "40", "--usable", "36", "--spend-minor", "6000",
    "--at", "2026-12-26T18:00")


def _fraction(payload: dict[str, object], *keys: str) -> object:
    node: object = payload
    for key in keys:
        assert isinstance(node, dict)
        node = node[key]
    assert isinstance(node, dict)
    return node["fraction"]


def test_launch_record_summary_below_target_payload(db: Path) -> None:
    launched = cli_json(db, 0, "--actor", ACTOR, *LAUNCH)
    campaign = launched["campaign"]
    assert isinstance(campaign, dict) and campaign["blood_group"] == "O-"
    assert campaign["required_antigens"] == ["K", "Fya"]
    mix = campaign["mix"]
    assert isinstance(mix, dict) and mix["planned_cost_minor"] == 20_600
    assert _fraction(launched, "campaign", "mix", "shares", "sms") == "2/5"
    assert _fraction(launched, "assessment", "required_usable_per_day") == "40/7"
    recorded = cli_json(db, 1, "--actor", ACTOR, *RECORD)  # below target, full payload
    assert _fraction(recorded, "assessment", "response_rate") == "3/10"
    assert _fraction(recorded, "assessment", "booking_rate") == "2/3"
    assert _fraction(recorded, "assessment", "cost_per_usable_minor") == "500/3"
    assert _fraction(recorded, "assessment", "capacity_utilisation") == "5/4"
    assessment = recorded["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["below_target"] is True
    assert assessment["stop_reasons"] == ["capacity_overrun"]
    summary = cli_json(db, 1, "recall-campaign", "summary")
    assert summary["count"] == 1 and summary["total_usable"] == 36
    assert summary["worst_progress_campaign"] == "RC-1"
    one = cli_json(db, 1, "recall-campaign", "summary", "RC-1")
    outcomes = one["outcomes"]
    assert isinstance(outcomes, list) and len(outcomes) == 1
    text = cli_text(db, 1, "recall-campaign", "summary", "RC-1")
    assert "usable 36/80" in text and "day 1" in text
    assert "no recall campaigns" in cli_text(db, 0, "recall-campaign", "summary",
                                              "--group", "A+")


def test_target_met_exits_zero_and_tight_pace_exits_one(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, *LAUNCH)
    met = cli_json(db, 0, "--actor", ACTOR, "recall-campaign", "record", "RC-1",
                   "--id", "OUT-1", "--day", "5", "--contacted", "600",
                   "--responses", "300", "--bookings", "200", "--donations", "100",
                   "--usable", "80", "--spend-minor", "20000",
                   "--at", "2026-12-30T18:00")
    assert _fraction(met, "assessment", "target_progress") == "1"
    cli_json(db, 0, "recall-campaign", "summary")
    tight = tuple("5" if part == "40" else part for part in LAUNCH)
    tight = tuple("RC-2" if part == "RC-1" else part for part in tight)
    launched = cli_json(db, 1, "--actor", ACTOR, *tight)  # 40/7 per day > capacity 5
    assessment = launched["assessment"]
    assert isinstance(assessment, dict) and assessment["pace_feasible"] is False


def test_bad_input_exits_two(db: Path) -> None:
    assert_blank_actor(db, *LAUNCH)
    bad_mix = tuple("399" if part == "400" else part for part in LAUNCH)
    assert cli_json(db, 2, "--actor", ACTOR, *bad_mix)["error"] == "channel_mix_mismatch"
    bad_group = tuple("Z-" if part == "O-" else part for part in LAUNCH)
    assert cli_json(db, 2, "--actor", ACTOR, *bad_group)["error"] == "unknown_blood_group"
    cli_json(db, 0, "--actor", ACTOR, *LAUNCH)
    widened = tuple("76" if part == "50" else part for part in RECORD)
    assert cli_json(db, 2, "--actor", ACTOR, *widened)["error"] == "funnel_widens"
    assert cli_json(db, 1, "recall-campaign", "summary", "RC-9")["error"] == \
        "campaign_not_found"
