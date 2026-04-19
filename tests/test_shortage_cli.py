"""Shortage CLI: exit codes, exact payloads, role classification."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation


def assess_cli(db: Path, expect: int, assessment_id: str, units: str, *,
               group: str = "O-", at: str = "2026-12-26T09:00") -> dict[str, object]:
    """Record one Central red-cell cell through the real CLI."""
    return cli_json(db, expect, "--actor", ACTOR, "shortage", "assess",
                    "--id", assessment_id, "--site", "Central",
                    "--component-type", "red_cells", "--blood-group", group,
                    "--available", units, "--daily-use", "10", "--at", at)


def test_assess_amber_exits_1_with_exact_payload(db: Path) -> None:
    payload = assess_cli(db, 1, "SH-1", "40")
    assert payload["level"] == "amber" and payload["raw_level"] == "amber"
    assert payload["previous_level"] is None and payload["direction"] == "first"
    assert payload["cover_days"]["fraction"] == "4"  # type: ignore[index]
    assert payload["cover_ratio"]["fraction"] == "4/5"  # type: ignore[index]
    assert payload["red_below_days"]["fraction"] == "3"  # type: ignore[index]
    assert payload["amber_below_days"]["fraction"] == "5"  # type: ignore[index]
    assert payload["exit_threshold_days"]["fraction"] == "6"  # type: ignore[index]
    assert payload["units_to_green"] == 10 and payload["units_to_exit"] == 20
    elective = payload["elective"]
    assert isinstance(elective, dict)
    assert elective["decision"] == "consultant_review"
    assert elective["review_above_units"] == 2
    playbook = payload["playbook"]
    assert isinstance(playbook, list)
    assert [step["kind"] for step in playbook] == [  # type: ignore[index]
        "targeted_group_appeal", "inter_site_transfer", "hospital_notification",
        "elective_triage_review", "routine_stocktake"]
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["daily_use"]["fraction"] == "10"  # type: ignore[index]


def test_assess_green_exits_0_and_hysteresis_holds_amber(db: Path) -> None:
    assess_cli(db, 1, "SH-1", "40")
    held = assess_cli(db, 1, "SH-2", "55", at="2026-12-26T15:00")
    assert held["raw_level"] == "green" and held["level"] == "amber"
    assert held["direction"] == "held" and held["previous_level"] == "amber"
    text = cli_text(db, 0, "--actor", ACTOR, "shortage", "assess", "--id", "SH-3",
                    "--site", "Central", "--component-type", "red_cells",
                    "--blood-group", "O-", "--available", "60", "--daily-use", "10",
                    "--at", "2026-12-26T21:00")
    assert "cover 6 days" in text and "green (de-escalated)" in text


def test_action_and_communication_log(db: Path) -> None:
    assess_cli(db, 1, "SH-1", "40")
    appeal = cli_json(db, 1, "--actor", ACTOR, "shortage", "action", "SH-1",
                      "--id", "ACT-1", "--kind", "targeted_group_appeal",
                      "--units", "10", "--at", "2026-12-26T10:00")
    assert "targeted_group_appeal" not in appeal["missing_actions"]  # type: ignore[operator]
    comm = cli_json(db, 1, "--actor", ACTOR, "shortage", "action", "SH-1",
                    "--id", "ACT-2", "--kind", "hospital_notification",
                    "--hospital", "General", "--channel", "phone",
                    "--acknowledged", "--at", "2026-12-26T10:30")
    action = comm["action"]
    assert isinstance(action, dict)
    assert action["hospital_name"] == "General" and action["acknowledged"] is True
    one = cli_json(db, 1, "shortage", "summary", "SH-1")
    assert one["action_count"] == 2
    communications = one["communications"]
    assert isinstance(communications, list) and len(communications) == 1
    assert communications[0]["action_id"] == "ACT-2"  # type: ignore[index]
    assert one["missing_actions"] == [
        "inter_site_transfer", "elective_triage_review", "routine_stocktake"]
    text = cli_text(db, 1, "shortage", "summary", "SH-1")
    assert "General via phone" in text


def test_summary_current_standing(db: Path) -> None:
    empty = cli_json(db, 0, "shortage", "summary")
    assert empty["total_cells"] == 0 and empty["worst_level"] is None
    assess_cli(db, 1, "SH-1", "40")
    assess_cli(db, 1, "SH-2", "20", group="A+")
    payload = cli_json(db, 1, "shortage", "summary")
    assert (payload["total_cells"], payload["amber_cells"],
            payload["red_cells"]) == (2, 1, 1)
    assert payload["worst_level"] == "red"
    assert payload["units_to_green"] == 40
    assert payload["daily_use"]["fraction"] == "20"  # type: ignore[index]
    cells = payload["cells"]
    assert isinstance(cells, list)
    assert cells[0]["level"] == "red"  # worst first  # type: ignore[index]
    by_component = payload["by_component"]
    assert isinstance(by_component, list) and len(by_component) == 1
    assert by_component[0]["units_to_green"] == 40  # type: ignore[index]
    text = cli_text(db, 1, "shortage", "summary", "--blood-group", "O-")
    assert "amber 1" in text and "red 0" in text
    assert payload["incomplete_cells"] == 2
    red_only = cli_json(db, 1, "shortage", "summary", "--level", "red")
    assert red_only["total_cells"] == 1 and red_only["amber_cells"] == 0
    cell = red_only["cells"][0]  # type: ignore[index]
    assert cell["substitute_groups"] == ["O-", "O+", "A-"]  # type: ignore[index]
    assert cell["universal_donor"] is False  # type: ignore[index]
    assert cell["units_after_one_day"]["fraction"] == "10"  # type: ignore[index]


def test_bad_input_exits_2(db: Path) -> None:
    assert_blank_actor(db, "shortage", "assess", "--id", "SH-1", "--site", "C",
                       "--component-type", "red_cells", "--blood-group", "O-",
                       "--available", "40", "--daily-use", "10")
    bad_use = cli_json(db, 2, "--actor", ACTOR, "shortage", "assess",
                       "--id", "SH-1", "--site", "Central",
                       "--component-type", "red_cells", "--blood-group", "O-",
                       "--available", "40", "--daily-use", "-1")
    assert bad_use["error"] == "implausible_daily_use"
    bad_group = cli_json(db, 2, "--actor", ACTOR, "shortage", "assess",
                         "--id", "SH-9", "--site", "C",
                         "--component-type", "red_cells", "--blood-group", "Z+",
                         "--available", "40", "--daily-use", "10")
    assert bad_group["error"] == "unknown_blood_group"
    assess_cli(db, 1, "SH-1", "40")
    duplicate = assess_cli(db, 1, "SH-1", "40")
    assert duplicate["error"] == "duplicate_assessment"
    off_playbook = cli_json(db, 1, "--actor", ACTOR, "shortage", "action", "SH-1",
                            "--id", "ACT-9", "--kind", "elective_deferral")
    assert off_playbook["error"] == "action_not_in_playbook"
    missing = cli_json(db, 1, "shortage", "summary", "SH-404")
    assert missing["error"] == "assessment_not_found"


def test_shortage_verb_classification() -> None:
    assert is_mutation(["assess"], "shortage")
    assert is_mutation(["action"], "shortage")
    assert not is_mutation(["summary"], "shortage")
    # Committee action container and MTP assess read are untouched.
    assert not is_mutation(["action", "list"], "committee")
    assert not is_mutation(["assess"], "mtp")
