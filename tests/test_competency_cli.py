"""Competency CLI: full flow, exit codes, payloads, role enforcement."""

from __future__ import annotations

from pathlib import Path

from conftest import cli_json, cli_text, run_cli

QUALITY = ("--actor", "quality-1")


def _seed(db: Path) -> None:
    cli_text(db, 0, *QUALITY, "competency", "define", "--id", "COMP-TEST",
             "--title", "Group and screen bench work", "--area", "testing",
             "--method", "observation", "--validity-months", "1")
    cli_text(db, 0, *QUALITY, "competency", "staff-add", "--id", "STF-1",
             "--operator", "tech-1", "--name", "Tess Technician",
             "--job-title", "biomedical scientist")


def _train_and_assess(db: Path, outcome: str = "competent") -> dict[str, object]:
    cli_text(db, 0, "--actor", "lead-1", "competency", "train", "--id", "TRN-1",
             "--staff", "STF-1", "--competency", "COMP-TEST", "--on", "2026-01-10",
             "--trainer", "lead-1")
    return cli_json(db, 0, "--actor", "lead-1", "competency", "assess", "--id", "ASM-1",
                    "--staff", "STF-1", "--competency", "COMP-TEST", "--on", "2026-01-31",
                    "--assessor", "lead-1", "--outcome", outcome,
                    "--evidence", "observed three runs")


def test_full_flow_check_matrix_overdue(db: Path) -> None:
    _seed(db)
    refused = cli_json(db, 1, "competency", "check", "tech-1", "--area", "testing",
                       "--on", "2026-02-01")
    assert refused["authorisation"] == {  # type: ignore[comparison-overlap]
        "operator_name": "tech-1", "area": "testing", "on": "2026-02-01",
        "authorised": False, "reason_codes": ["untrained:COMP-TEST"],
        "standings": [{"staff_id": "STF-1", "operator_name": "tech-1",
                       "competency_id": "COMP-TEST", "area": "testing",
                       "status": "untrained", "renewal_due": None, "assessed_on": None,
                       "assessment_id": None, "days_overdue": 0, "days_until_due": None}]}
    assessed = _train_and_assess(db)
    assert assessed["assessment"]["renewal_due"] == "2026-02-28"  # type: ignore[index]
    granted = cli_text(db, 0, "competency", "check", "tech-1", "--area", "testing",
                       "--on", "2026-02-28")
    assert "is competent for testing on 2026-02-28" in granted
    matrix = cli_json(db, 0, "competency", "matrix", "--on", "2026-02-01",
                      "--within-days", "7")
    assert matrix["counts"] == {"competent": 1, "due_soon": 0, "expired": 0, "not_yet": 0,
                                "awaiting_assessment": 0, "untrained": 0}
    assert matrix["by_area"] == {"testing": {"current": 1, "total": 1}}
    assert matrix["rows"][0]["current_count"] == 1  # type: ignore[index]
    chased = cli_json(db, 1, "competency", "overdue", "--on", "2026-03-02")
    assert chased["count"] == 1
    entry = chased["entries"][0]  # type: ignore[index]
    assert (entry["status"], entry["days_overdue"], entry["renewal_due"]) == (
        "expired", 2, "2026-02-28")
    assert "nothing to chase" in cli_text(db, 0, "competency", "overdue",
                                          "--on", "2026-02-01", "--within-days", "0")


def test_not_yet_and_unknown_operator_exit_one_with_payload(db: Path) -> None:
    _seed(db)
    assessed = _train_and_assess(db, outcome="not-yet")
    assert assessed["assessment"]["renewal_due"] is None  # type: ignore[index]
    verdict = cli_json(db, 1, "competency", "check", "tech-1", "--area", "testing",
                       "--on", "2026-02-01")
    assert verdict["authorisation"]["reason_codes"] == ["not_yet:COMP-TEST"]  # type: ignore[index]
    ghost = cli_json(db, 1, "competency", "check", "ghost-1", "--area", "testing",
                     "--on", "2026-02-01")
    assert ghost["authorisation"]["reason_codes"] == ["unknown_staff"]  # type: ignore[index]
    assert cli_json(db, 1, "competency", "overdue", "--on", "2026-02-01")["count"] == 1


def test_unusable_input_exits_two(db: Path) -> None:
    _seed(db)
    for argv in (
        ("competency", "define", "--id", "COMP-2", "--title", "X", "--area", "pharmacy",
         "--method", "observation", "--validity-months", "12"),
        ("competency", "define", "--id", "COMP-2", "--title", "X", "--area", "testing",
         "--method", "vibes", "--validity-months", "12"),
        ("competency", "define", "--id", "COMP-2", "--title", "X", "--area", "testing",
         "--method", "observation", "--validity-months", "0"),
        ("competency", "assess", "--id", "ASM-1", "--staff", "STF-1",
         "--competency", "COMP-TEST", "--on", "31-01-2026", "--assessor", "lead-1",
         "--outcome", "competent", "--evidence", "seen"),
        ("competency", "matrix", "--on", "2026-02-01", "--within-days", "-1"),
        ("competency", "check", "tech-1", "--area", "pharmacy"),
    ):
        code, text = run_cli(db, *QUALITY, *argv)
        assert code == 2, (argv, text)
    code, text = run_cli(db, "competency", "staff-add", "--id", "STF-2",
                         "--operator", "tech-2", "--name", "No Actor")
    assert (code, "blank_actor" in text) == (2, True)


def test_viewer_reads_but_cannot_mutate(db: Path) -> None:
    cli_text(db, 0, "--actor", "boss-1", "operator", "add",
             "--actor-name", "boss-1", "--role", "admin")
    cli_text(db, 0, "--actor", "boss-1", "operator", "add",
             "--actor-name", "watcher-1", "--role", "viewer")
    cli_text(db, 0, "--actor", "boss-1", "competency", "define", "--id", "COMP-TEST",
             "--title", "Bench work", "--area", "testing", "--method", "observation",
             "--validity-months", "12")
    cli_text(db, 0, "--actor", "boss-1", "competency", "staff-add", "--id", "STF-1",
             "--operator", "tech-1", "--name", "Tess Technician")
    code, text = run_cli(db, *QUALITY, "competency", "matrix", "--on", "2026-02-01")
    assert code == 0, text  # reads are never role-checked
    code, text = run_cli(db, "--actor", "watcher-1", "competency", "define",
                         "--id", "COMP-2", "--title", "X", "--area", "testing",
                         "--method", "observation", "--validity-months", "12")
    assert (code, "permission_denied" in text) == (1, True)
    code, _ = run_cli(db, "--actor", "watcher-1", "competency", "check", "tech-1",
                      "--area", "testing", "--on", "2026-02-01")
    assert code == 1  # not competent yet, but the read itself was allowed


def test_matrix_without_staff(db: Path) -> None:
    assert "no staff registered" in cli_text(db, 0, "competency", "matrix",
                                             "--on", "2026-02-01")
    payload = cli_json(db, 0, "competency", "matrix", "--area", "clinical",
                       "--on", "2026-02-01")
    assert (payload["rows"], payload["area"]) == ([], "clinical")
