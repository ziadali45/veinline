"""CLI: enrol, below-target payloads exit 1, bad input exit 2."""

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, register_donor
from veinline.phenotypes import ANTIGEN_ORDER

NEGATIVE_FLAGS = [flag for name in ANTIGEN_ORDER for flag in ("--negative", name)]


def _typed_panel_donor(db: Path, donor_id: str = "D-1") -> None:
    assert register_donor(db, donor_id)[0] == 0
    cli_json(db, 0, "--actor", ACTOR, "phenotype", "record", donor_id,
             *NEGATIVE_FLAGS, "--tested-at", "2026-12-20T09:30")
    cli_json(db, 0, "--actor", ACTOR, "donor-panel", "enrol", donor_id,
             "--on", "2026-12-21")


def test_enrol_and_reports_meet_small_targets(db: Path) -> None:
    _typed_panel_donor(db)
    coverage = cli_json(db, 0, "donor-panel", "coverage", "--on", "2026-12-24",
                        "--panel-size-target", "1", "--negative-target", "1")
    assert coverage["meets_target"] is True and coverage["panel_size"] == 1
    rows = coverage["by_antigen"]
    assert isinstance(rows, list) and len(rows) == 16
    assert rows[4]["antigen"] == "K"  # type: ignore[index]
    assert rows[4]["negative_share_of_typed"]["fraction"] == "1"  # type: ignore[index]
    summary = cli_json(db, 0, "donor-panel", "summary", "--on", "2026-12-24",
                       "--panel-size-target", "1", "--negative-target", "1",
                       "--activity-percent", "1", "--retention-percent", "1")
    assert summary["meets_target"] is True
    readiness = summary["readiness"]
    assert isinstance(readiness, dict) and readiness["band"] == "ready"
    text = cli_text(db, 0, "donor-panel", "summary", "--on", "2026-12-24",
                    "--panel-size-target", "1", "--negative-target", "1",
                    "--activity-percent", "1", "--retention-percent", "1")
    assert "panel 1 donors" in text and "ready" in text


def test_below_target_payloads_exit_one(db: Path) -> None:
    _typed_panel_donor(db)
    coverage = cli_json(db, 1, "donor-panel", "coverage", "--on", "2026-12-24")
    assert coverage["meets_target"] is False
    assert coverage["panel_shortfall"] == 199
    assert coverage["recruitment_need"] == 199
    assert "panel_below_size_target" in coverage["reason_codes"]  # type: ignore[operator]
    summary = cli_json(db, 1, "donor-panel", "summary", "--on", "2026-12-24")
    assert summary["meets_target"] is False
    assert "search_readiness_below_target" in summary["reason_codes"]  # type: ignore[operator]


def test_enrol_refusals_and_bad_input(db: Path) -> None:
    _typed_panel_donor(db)
    duplicate = cli_json(db, 1, "--actor", ACTOR, "donor-panel", "enrol", "D-1",
                         "--on", "2026-12-22")
    assert duplicate["error"] == "duplicate_panel_member"
    assert_blank_actor(db, "donor-panel", "enrol", "D-1", "--on", "2026-12-22")
    bad = cli_json(db, 2, "donor-panel", "coverage", "--panel-size-target", "0")
    assert bad["error"] == "panel_size_target_out_of_range"
    bad_percent = cli_json(db, 2, "donor-panel", "summary",
                           "--readiness-percent", "soon")
    assert bad_percent["error"] == "bad_readiness"
    missing = cli_json(db, 1, "--actor", ACTOR, "donor-panel", "enrol", "D-404")
    assert missing["error"] == "donor_not_found"
