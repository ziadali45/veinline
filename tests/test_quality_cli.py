"""CLI: quality commands, payloads, and exact exit codes."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text

RAISE = ("quality", "raise", "--id", "NC-1", "--area", "testing", "--severity", "major",
         "--description", "analyser QC skipped", "--reported-at", "2026-12-24T09:30",
         "--linked-type", "donation", "--linked-id", "DON-1")


def raise_nc(db: Path) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, *RAISE)


def test_raise_list_show_and_investigate(db: Path) -> None:
    payload = raise_nc(db)
    record = payload["nonconformance"]
    assert isinstance(record, dict)
    assert record["status"] == "open" and record["reported_by"] == ACTOR
    assert record["linked_entity_id"] == "DON-1"
    listed = cli_json(db, 0, "quality", "list", "--area", "testing")
    assert listed["count"] == 1
    assert cli_json(db, 0, "quality", "list", "--severity", "critical")["count"] == 0
    shown = cli_json(db, 0, "quality", "show", "NC-1")
    assert shown["capa_actions"] == []
    text = cli_text(db, 0, "quality", "list")
    assert "NC-1\ttesting\tmajor\topen" in text
    moved = cli_json(db, 0, "--actor", ACTOR, "quality", "investigate", "NC-1",
                     "--root-cause", "rota gap")
    moved_record = moved["nonconformance"]
    assert isinstance(moved_record, dict)
    assert moved_record["status"] == "under_investigation"
    assert moved_record["root_cause"] == "rota gap"


def test_raise_without_actor_or_with_bad_area_is_unusable(db: Path) -> None:
    refused = cli_json(db, 2, *RAISE)
    assert refused["error"] == "blank_reported_by"
    bad_area = cli_json(db, 2, "--actor", ACTOR, "quality", "raise", "--id", "NC-2",
                        "--area", "warehouse", "--severity", "minor",
                        "--description", "misplaced box")
    assert bad_area["error"] == "unknown_area"
    missing = cli_json(db, 1, "quality", "show", "NC-404")
    assert missing["error"] == "nonconformance_not_found"


def test_close_refused_before_investigation_then_succeeds(db: Path) -> None:
    raise_nc(db)
    early = cli_json(db, 1, "--actor", ACTOR, "quality", "close", "NC-1",
                     "--root-cause", "rota gap", "--at", "2026-12-25T09:30")
    assert early["error"] == "invalid_nonconformance_transition"
    cli_json(db, 0, "--actor", ACTOR, "quality", "investigate", "NC-1")
    no_cause = cli_json(db, 2, "--actor", ACTOR, "quality", "close", "NC-1",
                        "--at", "2026-12-25T09:30")
    assert no_cause["error"] == "root_cause_required"
    closed = cli_json(db, 0, "--actor", ACTOR, "quality", "close", "NC-1",
                      "--root-cause", "rota gap", "--at", "2026-12-25T09:30")
    record = closed["nonconformance"]
    assert isinstance(record, dict) and record["status"] == "closed"
    again = cli_json(db, 1, "--actor", ACTOR, "quality", "close", "NC-1",
                     "--at", "2026-12-26T09:30")
    assert again["error"] == "nonconformance_already_closed"
