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


def test_capa_flow_blocks_close_until_verified(db: Path) -> None:
    raise_nc(db)
    cli_json(db, 0, "--actor", ACTOR, "quality", "investigate", "NC-1",
             "--root-cause", "rota gap")
    added = cli_json(db, 0, "--actor", ACTOR, "quality", "capa-add", "--id", "CAPA-1",
                     "--nonconformance", "NC-1", "--kind", "corrective",
                     "--description", "retrain bench staff", "--owner", "quality-1",
                     "--due", "2027-01-15")
    action = added["capa_action"]
    assert isinstance(action, dict) and action["status"] == "planned"
    refused_close = cli_json(db, 1, "--actor", ACTOR, "quality", "close", "NC-1",
                             "--at", "2027-01-02T09:30")
    assert refused_close["error"] == "capa_actions_unverified"
    cli_json(db, 0, "--actor", ACTOR, "quality", "capa-progress", "CAPA-1",
             "--status", "done", "--at", "2027-01-10T09:30")
    early_verify = cli_json(db, 2, "--actor", ACTOR, "quality", "capa-progress", "CAPA-1",
                            "--status", "verified", "--at", "2027-01-11T09:30")
    assert early_verify["error"] == "capa_verify_required"
    verified = cli_json(db, 0, "--actor", ACTOR, "quality", "capa-verify", "CAPA-1",
                        "--effectiveness", "QC log complete for 30 days",
                        "--at", "2027-02-10T09:30")
    verified_action = verified["capa_action"]
    assert isinstance(verified_action, dict) and verified_action["verified_by"] == ACTOR
    shown = cli_json(db, 0, "quality", "show", "NC-1")
    shown_actions = shown["capa_actions"]
    assert isinstance(shown_actions, list) and len(shown_actions) == 1
    closed = cli_text(db, 0, "--actor", ACTOR, "quality", "close", "NC-1",
                      "--at", "2027-02-11T09:30")
    assert "closed" in closed


def test_documents_supersede_and_listing(db: Path) -> None:
    added = cli_json(db, 0, "--actor", ACTOR, "quality", "document-add", "--id", "SOP-QC-01",
                     "--title", "Analyser QC", "--version", "2.1",
                     "--effective", "2026-12-01", "--review-due", "2027-06-01")
    document = added["document"]
    assert isinstance(document, dict) and document["status"] == "effective"
    bad_version = cli_json(db, 2, "--actor", ACTOR, "quality", "document-add",
                           "--id", "SOP-X", "--title", "X", "--version", "v1",
                           "--effective", "2026-12-01", "--review-due", "2027-06-01")
    assert bad_version["error"] == "invalid_document_version"
    superseding = cli_json(db, 0, "--actor", ACTOR, "quality", "document-supersede",
                           "SOP-QC-01", "--id", "SOP-QC-02", "--version", "3.0",
                           "--effective", "2027-01-01", "--review-due", "2028-01-01")
    new_document = superseding["document"]
    assert isinstance(new_document, dict)
    assert new_document["title"] == "Analyser QC"  # inherited from the replaced version
    assert new_document["supersedes_id"] == "SOP-QC-01"
    effective = cli_json(db, 0, "quality", "documents", "--status", "effective")
    assert effective["count"] == 1
    text = cli_text(db, 0, "quality", "documents")
    assert "SOP-QC-01\tv2.1\tsuperseded" in text


def test_overdue_exit_one_with_payload_and_summary(db: Path) -> None:
    raise_nc(db)
    cli_json(db, 0, "--actor", ACTOR, "quality", "investigate", "NC-1",
             "--root-cause", "rota gap")
    cli_json(db, 0, "--actor", ACTOR, "quality", "capa-add", "--id", "CAPA-1",
             "--nonconformance", "NC-1", "--kind", "corrective",
             "--description", "retrain bench staff", "--owner", "quality-1",
             "--due", "2027-01-10")
    cli_json(db, 0, "--actor", ACTOR, "quality", "document-add", "--id", "SOP-QC-01",
             "--title", "Analyser QC", "--version", "2.1",
             "--effective", "2026-12-01", "--review-due", "2027-01-05")
    clean = cli_json(db, 0, "quality", "overdue", "--on", "2027-01-05")
    assert clean["count"] == 0
    late = cli_json(db, 1, "quality", "overdue", "--on", "2027-01-20")
    assert late["count"] == 2
    late_capa = late["capa_actions"]
    assert isinstance(late_capa, list) and late_capa[0]["days_overdue"] == 10
    text = cli_text(db, 1, "quality", "overdue", "--on", "2027-01-20")
    assert "overdue CAPA\tCAPA-1" in text and "overdue review\tSOP-QC-01" in text
    summary_payload = cli_json(db, 0, "quality", "summary", "--on", "2027-01-20")
    summary = summary_payload["summary"]
    assert isinstance(summary, dict)
    assert summary["by_area"]["testing"] == 1
    assert summary["overdue_capa"] == 1 and summary["overdue_document_reviews"] == 1
    summary_text = cli_text(db, 0, "quality", "summary", "--on", "2027-01-20")
    assert "by severity: minor 0, major 1, critical 0" in summary_text
    bad_date = cli_json(db, 2, "quality", "overdue", "--on", "20-01-2027")
    assert bad_date["error"] == "bad_date"
