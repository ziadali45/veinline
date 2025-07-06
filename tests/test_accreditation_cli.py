"""Accreditation CLI: catalogue to readiness, exit codes 0/1/2."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR, cli_json, cli_text

CLAUSES = (("CL-1", "4.1", "governance", "mandatory"),
           ("CL-2", "4.2", "governance", "mandatory"),
           ("CL-3", "5.1", "testing", "mandatory"),
           ("CL-4", "5.2", "testing", "recommended"))


def catalogue(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "accreditation", "standard-add", "--id", "STD-1",
             "--title", "Transfusion Service Standard", "--body", "National Board",
             "--version", "2026.1", "--effective", "2026-01-01",
             "--review-due", "2028-12-31")
    for clause_id, ref, group, level in CLAUSES:
        cli_json(db, 0, "--actor", ACTOR, "accreditation", "clause-add",
                 "--id", clause_id, "--standard", "STD-1", "--ref", ref,
                 "--group", group, "--title", f"Clause {ref}", "--level", level,
                 "--requirement", "Shall be done.")
        cli_json(db, 0, "--actor", ACTOR, "accreditation", "evidence-add",
                 "--id", f"EV-{clause_id}", "--clause", clause_id,
                 "--title", f"Evidence {ref}", "--reference", f"DOC-{ref}",
                 "--collected-on", "2026-06-01", "--expires-on", "2027-06-01")


@pytest.fixture()
def seeded_db(db: Path) -> Path:
    catalogue(db)
    return db


def add_action(db: Path, action_id: str, finding_id: str, owner: str = "owner") -> dict:
    return cli_json(db, 0, "--actor", ACTOR, "accreditation", "action-add",
                    "--id", action_id, "--finding", finding_id,
                    "--description", f"answer {finding_id}", "--owner", owner)


def assess_all(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "accreditation", "assessment-add", "--id", "AS-1",
             "--standard", "STD-1", "--scheduled-on", "2026-12-01")
    cli_json(db, 0, "--actor", ACTOR, "accreditation", "assessment-start", "AS-1",
             "--at", "2026-12-01T09:00")
    outcomes = {"CL-1": "conforming", "CL-2": "minor", "CL-3": "observation",
                "CL-4": "major"}
    for clause_id, outcome in outcomes.items():
        payload = cli_json(db, 0, "--actor", ACTOR, "accreditation", "assess", "AS-1",
                           "--id", f"F-{clause_id}", "--clause", clause_id,
                           "--outcome", outcome, "--raised-on", "2026-12-01",
                           "--description", "" if outcome == "conforming" else "gap",
                           "--evidence", f"EV-{clause_id}")
        finding = payload["finding"]
        assert isinstance(finding, dict) and finding["outcome"] == outcome


def test_catalogue_commands_and_listings(seeded_db: Path) -> None:
    standards = cli_json(seeded_db, 0, "accreditation", "standards")
    assert standards["count"] == 1
    clauses = cli_json(seeded_db, 0, "accreditation", "clauses", "STD-1", "--group", "testing")
    assert clauses["count"] == 2
    evidence = cli_json(seeded_db, 0, "accreditation", "evidence", "--clause", "CL-1")
    assert evidence["count"] == 1
    text = cli_text(seeded_db, 0, "accreditation", "standards")
    assert "STD-1\tNational Board\t2026.1" in text
    ready = cli_json(seeded_db, 0, "accreditation", "readiness", "STD-1", "--on", "2026-12-24")
    report = ready["readiness"]
    assert isinstance(report, dict)
    assert report["ready"] is True and report["blockers"] == []
    assert report["evidence_coverage"] == {"fraction": "1", "numerator": 1,
                                           "denominator": 1, "decimal": "1"}


def test_assessment_score_actions_and_close(seeded_db: Path) -> None:
    assess_all(seeded_db)
    findings = cli_json(seeded_db, 0, "accreditation", "findings", "AS-1")
    assert findings["count"] == 4
    score = cli_json(seeded_db, 1, "accreditation", "score", "AS-1")  # major present: exit 1
    payload = score["score"]
    assert isinstance(payload, dict)
    assert payload["overall"] == {"fraction": "1/2", "numerator": 1,
                                  "denominator": 2, "decimal": "0.5"}
    assert (payload["major"], payload["minor"], payload["observations"]) == (1, 1, 1)
    groups = {group["clause_group"]: group["score"] for group in payload["groups"]}
    assert groups["governance"]["fraction"] == "1/2"
    assert groups["testing"]["fraction"] == "1/2"
    minor = add_action(seeded_db, "CA-2", "F-CL-2", owner="quality-lead")
    action = minor["action"]
    assert isinstance(action, dict) and action["due_date"] == "2027-03-01"
    add_action(seeded_db, "CA-4", "F-CL-4", owner="lab-lead")
    actions = cli_json(seeded_db, 0, "accreditation", "actions", "--finding", "F-CL-4")
    assert actions["count"] == 1
    closed = cli_json(seeded_db, 1, "--actor", ACTOR, "accreditation", "assessment-close", "AS-1",
                      "--conclusion", "accredited with actions",
                      "--at", "2026-12-20T09:00")
    assessment = closed["assessment"]
    assert isinstance(assessment, dict) and assessment["status"] == "closed"
    listed = cli_json(seeded_db, 0, "accreditation", "assessments", "--standard", "STD-1",
                      "--status", "closed")
    assert listed["count"] == 1


def test_readiness_overdue_and_summary_exit_one_with_payload(seeded_db: Path) -> None:
    assess_all(seeded_db)
    add_action(seeded_db, "CA-2", "F-CL-2")
    add_action(seeded_db, "CA-4", "F-CL-4")
    report = cli_json(seeded_db, 1, "accreditation", "readiness", "STD-1",
                      "--on", "2027-01-15")["readiness"]
    assert isinstance(report, dict) and report["ready"] is False
    assert report["blockers"] == ["open_major_finding:5.2", "overdue_action:CA-4"]
    overdue = cli_json(seeded_db, 1, "accreditation", "overdue", "--on", "2027-01-15")
    assert overdue["count"] == 1
    entries = overdue["overdue_actions"]
    assert isinstance(entries, list) and entries[0]["days_overdue"] == 15
    summary = cli_json(seeded_db, 1, "accreditation", "summary", "--on", "2027-01-15")["summary"]
    assert isinstance(summary, dict)
    assert (summary["ready_standards"], summary["overdue_actions"]) == (0, 1)
    for status in ("done", "verified"):
        cli_json(seeded_db, 0, "--actor", ACTOR, "accreditation", "action-progress", "CA-4",
                 "--status", status, "--at", "2026-12-24T09:00")
    assert cli_json(seeded_db, 0, "accreditation", "overdue", "--on", "2027-01-15")["count"] == 0
    ready = cli_json(seeded_db, 0, "accreditation", "readiness", "STD-1",
                     "--on", "2026-12-24")["readiness"]
    assert isinstance(ready, dict) and ready["ready"] is True
    assert cli_json(seeded_db, 0, "accreditation", "summary", "--on", "2026-12-24")


def test_unusable_input_exits_two(seeded_db: Path) -> None:
    unknown = cli_json(seeded_db, 1, "accreditation", "readiness", "STD-99")  # not found: exit 1
    assert unknown["error"] == "standard_not_found"
    bad_level = cli_json(seeded_db, 2, "--actor", ACTOR, "accreditation", "clause-add",
                         "--id", "CL-9", "--standard", "STD-1", "--ref", "9.1",
                         "--group", "other", "--title", "X", "--level", "optional",
                         "--requirement", "Y")
    assert bad_level["error"] == "unknown_requirement_level"
    no_actor = cli_json(seeded_db, 2, "accreditation", "standard-add", "--id", "STD-2",
                        "--title", "X", "--body", "Y", "--version", "1",
                        "--effective", "2026-01-01", "--review-due", "2027-01-01")
    assert no_actor["error"] == "blank_actor"
    text = cli_text(seeded_db, 1, "accreditation", "summary", "--on", "2029-06-01")
    assert "0/1 standards ready" in text  # review window passed, evidence expired
