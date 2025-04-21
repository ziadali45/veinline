"""Vigilance CLI: outcomes, payloads, and exact exit codes."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR, cli_json, cli_text
from haemovigilance_helpers import seed_issue, seed_stock_sibling
from veinline.store import Store

REPORT = ("vigilance", "report", "--id", "AE-1", "--unit", "U-1", "--hospital", "H-1",
          "--reported-at", "2026-12-24T07:00", "--onset", "immediate", "--type", "haemolytic",
          "--severity", "severe", "--imputability", "probable", "--outcome", "recovering",
          "--description", "rigors and dark urine")


@pytest.fixture()
def vigilance_db(db: Path) -> Path:
    """Database with U-1 issued to H-1 and a plasma sibling in stock."""
    with Store(db) as store:
        seed_issue(store, "U-1")
        seed_stock_sibling(store)
    return db


def test_report_list_show_investigate_conclude(vigilance_db: Path) -> None:
    payload = cli_json(vigilance_db, 0, "--actor", ACTOR, *REPORT)
    event = payload["event"]
    assert isinstance(event, dict)
    assert event["status"] == "reported" and event["recall_required"] is True
    assert event["recall_reason"] == "probable_haemolytic"
    listed = cli_json(vigilance_db, 0, "vigilance", "list", "--hospital", "H-1")
    assert listed["count"] == 1
    assert "AE-1\tU-1\tH-1\thaemolytic" in cli_text(vigilance_db, 0, "vigilance", "list")
    shown = cli_json(vigilance_db, 0, "vigilance", "show", "AE-1")
    shown_event = shown["event"]
    assert isinstance(shown_event, dict) and shown_event["recall"] is None
    investigating = cli_json(vigilance_db, 0, "--actor", ACTOR, "vigilance", "investigate",
                             "AE-1", "--notes", "samples requested")
    inv_event = investigating["event"]
    assert isinstance(inv_event, dict) and inv_event["status"] == "under_investigation"
    concluded = cli_json(vigilance_db, 0, "--actor", ACTOR, "vigilance", "conclude", "AE-1",
                         "--findings", "DAT positive", "--imputability", "definite",
                         "--outcome", "recovered", "--at", "2026-12-24T08:00")
    done = concluded["event"]
    assert isinstance(done, dict)
    assert (done["status"], done["imputability"], done["outcome"]) == (
        "concluded", "definite", "recovered")
    assert done["findings"] == "samples requested; DAT positive"


def test_recall_exit_1_with_payload_then_refused(vigilance_db: Path) -> None:
    cli_json(vigilance_db, 0, "--actor", ACTOR, *REPORT)
    payload = cli_json(vigilance_db, 1, "--actor", ACTOR, "vigilance", "recall", "AE-1",
                       "--at", "2026-12-24T08:00")
    report = payload["recall_report"]
    assert isinstance(report, dict)
    assert report["recall_required"] is True
    quarantined = report["quarantined"]
    assert isinstance(quarantined, list)
    assert [unit["unit_id"] for unit in quarantined] == ["U-STOCK"]
    shown = cli_json(vigilance_db, 0, "vigilance", "show", "AE-1")
    shown_event = shown["event"]
    assert isinstance(shown_event, dict)
    recall = shown_event["recall"]
    assert isinstance(recall, dict) and recall["recall_id"] == "REC-AE-1"
    refused = cli_json(vigilance_db, 1, "--actor", ACTOR, "vigilance", "recall", "AE-1")
    assert refused["error"] == "recall_already_initiated"


def test_recall_text_names_affected_orders_and_hospitals(db: Path) -> None:
    with Store(db) as recall_seed:
        seed_issue(recall_seed, "U-1")
        seed_issue(recall_seed, "U-ELSEWHERE", hospital_id="H-2", order_id="ORD-2")
        seed_stock_sibling(recall_seed)
    cli_json(db, 0, "--actor", ACTOR, *REPORT)
    text = cli_text(db, 1, "--actor", ACTOR, "vigilance", "recall", "AE-1",
                    "--at", "2026-12-24T08:00")
    assert "quarantined\tU-STOCK\twas available" in text
    assert "issued sibling\tU-ELSEWHERE\torder ORD-2\thospital H-2" in text
    assert text.splitlines()[-2:] == ["affected orders: ORD-2", "affected hospitals: H-2"]


def test_recall_not_required_exit_0(vigilance_db: Path) -> None:
    febrile = tuple("febrile" if arg == "haemolytic" else arg for arg in REPORT)
    cli_json(vigilance_db, 0, "--actor", ACTOR, *febrile)
    text = cli_text(vigilance_db, 0, "--actor", ACTOR, "vigilance", "recall", "AE-1")
    assert text.strip() == "no recall for AE-1: recipient_side_febrile"


@pytest.mark.parametrize(("argv", "exit_code", "error"), [
    (("--actor", ACTOR, *tuple("U-STOCK" if a == "U-1" else a for a in REPORT)),
     1, "unit_not_issued"),
    (("--actor", ACTOR, *tuple("U-404" if a == "U-1" else a for a in REPORT)),
     1, "unit_not_found"),
    (REPORT, 2, "blank_actor"),
    (("--actor", ACTOR, *tuple("anaphylactic" if a == "haemolytic" else a for a in REPORT)),
     2, "unknown_reaction_type"),
    (("vigilance", "show", "AE-404"), 1, "adverse_event_not_found"),
    (("vigilance", "list", "--status", "open"), 2, "unknown_investigation_status"),
    (("--actor", ACTOR, "vigilance", "conclude", "AE-404", "--findings", "x"),
     1, "adverse_event_not_found"),
])
def test_vigilance_error_codes(vigilance_db: Path, argv: tuple[str, ...], exit_code: int,
                               error: str) -> None:
    payload = cli_json(vigilance_db, exit_code, *argv)
    assert payload["error"] == error
