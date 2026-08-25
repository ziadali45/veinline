"""Discrepancy CLI: open/step/analyse/resolve exits and payloads."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

AT = "2027-01-10T09:00"
GRADES = ("--anti-a", "4", "--anti-b", "1", "--anti-d", "4", "--anti-a1", "4",
          "--anti-ab", "4", "--a1-cells", "0", "--b-cells", "3", "--o-cells", "0")


def open_case(db: Path, case_id: str = "DIS-1", *extra: str,
              expect: int = 0) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "discrepancy", "open", case_id,
                    "--ref", "PAT-9", "--sample", f"SMP-{case_id}", "--age", "70",
                    *GRADES, "--sepsis-or-malignancy", "--at", AT, *extra)


def test_acquired_b_flow_unresolved_then_resolved(db: Path) -> None:
    payload = open_case(db)
    assert payload["patterns"] == ["extra_reaction"]
    assert payload["assigned_group"] is None
    causes = payload["causes"]
    assert isinstance(causes, list) and isinstance(causes[0], dict)
    assert (causes[0]["cause"], causes[0]["score"]) == ("acquired_b", 80)
    components = payload["components"]
    assert isinstance(components, dict)
    assert (components["red_cell_group"], components["plasma_group"]) == ("O+", "AB")
    # Unresolved verdict exits 1 in both renderings, not an error.
    analysis = cli_json(db, 1, "discrepancy", "analyse", "DIS-1", "--as-of", AT)
    assert analysis["assignment_basis"] == "unresolved"
    assert "extra_reaction" in cli_text(db, 1, "discrepancy", "analyse", "DIS-1")
    # Signing off an unproven group is a conflict, exit 1.
    refused = cli_json(db, 1, "--actor", ACTOR, "discrepancy", "resolve", "DIS-1",
                       "--group", "A+", "--at", AT)
    assert refused["error"] == "discrepancy_group_not_proven"
    cli_json(db, 0, "--actor", ACTOR, "discrepancy", "step", "DIS-1", "STEP-1",
             "repeat_washed_cells", "--finding", "acquired_b_confirmed",
             "--suggested-group", "A+", "--at", AT)
    analysis = cli_json(db, 0, "discrepancy", "analyse", "DIS-1", "--as-of", AT)
    assert analysis["assigned_group"] == "A+"
    assert analysis["recommended_steps"] == []
    resolved = cli_json(db, 0, "--actor", ACTOR, "discrepancy", "resolve", "DIS-1",
                        "--group", "A+", "--at", AT)
    case = resolved["case"]
    assert isinstance(case, dict) and case["status"] == "resolved"
    cli_json(db, 0, "--actor", ACTOR, "discrepancy", "close", "DIS-1", "--at", AT)
    listing = cli_text(db, 0, "discrepancy", "list", "--patient", "PAT-9",
                       "--status", "closed")
    assert "DIS-1\tPAT-9" in listing and "assigned A+" in listing


def test_historical_agreement_and_overdue_and_moves(db: Path) -> None:
    payload = cli_json(
        db, 0, "--actor", ACTOR, "discrepancy", "open", "DIS-2", "--ref", "PAT-9",
        "--sample", "SMP-2", "--age", "80", "--anti-a", "4", "--anti-b", "0",
        "--anti-d", "4", "--anti-a1", "4", "--anti-ab", "4", "--a1-cells", "0",
        "--b-cells", "0", "--o-cells", "0", "--historical-group", "A+",
        "--priority", "urgent", "--at", AT)
    assert payload["patterns"] == ["missing_antibody"]
    assert payload["assigned_group"] == "A+"
    assert payload["assignment_basis"] == "historical_forward_agreement"
    cli_json(db, 0, "discrepancy", "analyse", "DIS-2", "--as-of", AT)
    cli_json(db, 0, "--actor", ACTOR, "discrepancy", "resolve", "DIS-2",
             "--group", "A+", "--at", AT)
    # A second urgent case, unresolved, breaches its four-hour clock.
    open_case(db, "DIS-3", "--priority", "urgent")
    cli_json(db, 0, "discrepancy", "overdue", "--as-of", "2027-01-10T12:00")
    overdue = cli_json(db, 1, "discrepancy", "overdue", "--as-of", "2027-01-10T14:00")
    assert overdue["count"] == 1
    assert "DIS-3" in cli_text(db, 1, "discrepancy", "overdue",
                               "--as-of", "2027-01-10T14:00")
    begun = cli_json(db, 0, "--actor", ACTOR, "discrepancy", "begin", "DIS-3",
                     "--at", AT)
    assert isinstance(begun["case"], dict)
    cli_json(db, 0, "--actor", ACTOR, "discrepancy", "cancel", "DIS-3", "--at", AT)
    cli_json(db, 0, "discrepancy", "overdue", "--as-of", "2027-01-12T14:00")
    assert "no overdue cases" in cli_text(db, 0, "discrepancy", "overdue",
                                          "--as-of", "2027-01-12T14:00")


def test_bad_input_blank_actor_and_mutation_verbs(db: Path) -> None:
    assert_blank_actor(db, "discrepancy", "open", "DIS-1", "--ref", "PAT-9",
                       "--sample", "SMP-1", "--age", "70", *GRADES, "--at", AT)
    bad_grade = cli_json(db, 2, "--actor", ACTOR, "discrepancy", "open", "DIS-1",
                         "--ref", "PAT-9", "--sample", "SMP-1", "--age", "70",
                         "--anti-a", "5", "--anti-b", "0", "--anti-d", "4",
                         "--anti-a1", "4", "--anti-ab", "4", "--a1-cells", "0",
                         "--b-cells", "3", "--o-cells", "0", "--at", AT)
    assert bad_grade["error"] == "discrepancy_grade_out_of_range"
    open_case(db)
    bad_step = cli_json(db, 2, "--actor", ACTOR, "discrepancy", "step", "DIS-1",
                        "STEP-1", "guesswork", "--finding", "inconclusive",
                        "--at", AT)
    assert bad_step["error"] == "unknown_step_kind"
    missing = cli_json(db, 1, "discrepancy", "analyse", "DIS-404")
    assert missing["error"] == "discrepancy_case_not_found"
    for verb in ("open", "step", "resolve", "begin", "close", "cancel"):
        assert is_mutation([verb], "discrepancy")
    for verb in ("analyse", "list", "overdue"):
        assert not is_mutation([verb], "discrepancy")
