"""Wastage CLI: payloads, exact fractions, exit 0/1/2 contract."""

from datetime import datetime, timezone
from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from veinline.store import Store
from wastage_helpers import make_location, seed_issued_unit, seed_wastage_unit

DEC = ("--from", "2026-12-01", "--to", "2026-12-31")


def seed_db(db: Path) -> None:
    with Store(db) as store:
        make_location(store)
        for index in range(9):
            seed_issued_unit(store, f"U-ISS-{index}",
                             issued_at=datetime(2026, 12, 10, 10,
                                                tzinfo=timezone.utc))
        seed_wastage_unit(store, "U-BRK", collected_days_ago=20)
        seed_wastage_unit(store, "U-SOON", component_type="platelets",
                          expires_in_days=2)


def test_record_then_summary_breach_exits_1(db: Path) -> None:
    seed_db(db)
    recorded = cli_json(db, 0, "--actor", ACTOR, "wastage", "record", "U-BRK",
                        "--id", "W-1", "--reason", "broken",
                        "--at", "2026-12-12T10:00")
    event = recorded["wastage_event"]
    assert isinstance(event, dict)
    assert event["reason"] == "broken" and event["category"] == "handling"
    assert event["avoidable"] is True and event["cost"] == "150.00"
    assert event["location_id"] == "FRIDGE-1"
    summary = cli_json(db, 1, "wastage", "summary", *DEC)  # 1/10 over 1/20 max
    assert summary["breaches"] == ["red_cells"]
    overall = summary["overall"]
    assert isinstance(overall, dict)
    assert overall["rate"] == {"fraction": "1/10", "numerator": 1,
                               "denominator": 10, "decimal": "0.1"}
    assert summary["total_cost"] == "150.00"
    text = cli_text(db, 1, "wastage", "summary", *DEC)
    assert "band breach" in text and "avoidable_share 1" in text


def test_summary_within_target_exits_0(db: Path) -> None:
    seed_db(db)
    summary = cli_json(db, 0, "wastage", "summary", "--from", "2026-11-01",
                       "--to", "2026-11-30")
    assert summary["breaches"] == []
    overall = summary["overall"]
    assert isinstance(overall, dict) and overall["rate"] is None


def test_pareto_payload_and_text(db: Path) -> None:
    seed_db(db)
    cli_json(db, 0, "--actor", ACTOR, "wastage", "record", "U-BRK",
             "--id", "W-1", "--reason", "broken", "--at", "2026-12-12T10:00")
    result = cli_json(db, 0, "wastage", "pareto", *DEC)
    rows = result["pareto"]
    assert isinstance(rows, list) and len(rows) == 1
    row = rows[0]
    assert isinstance(row, dict)
    assert row["reason"] == "broken" and row["vital_few"] is True
    share = row["share"]
    assert isinstance(share, dict) and share["fraction"] == "1"
    assert result["vital_few"] == ["broken"]
    assert "broken\thandling\tunits 1" in cli_text(db, 0, "wastage", "pareto", *DEC)


def test_expiry_risk_flagged_exits_1_and_clear_exits_0(db: Path) -> None:
    seed_db(db)
    # One platelet unit expiring in two days, no platelet demand
    # history: expected waste is the whole unit.
    risk = cli_json(db, 1, "wastage", "expiry-risk", "--at", "2026-12-24T09:30",
                    "--horizon-days", "7")
    assert risk["flagged"] == ["platelets/O-"]
    cells = risk["cells"]
    assert isinstance(cells, list) and len(cells) == 1
    cell = cells[0]
    assert isinstance(cell, dict)
    waste = cell["expected_waste"]
    assert isinstance(waste, dict) and waste["fraction"] == "1"
    assert cell["band"] == "high" and cell["unit_ids"] == ["U-SOON"]
    clear = cli_json(db, 0, "wastage", "expiry-risk", "--at", "2026-12-24T09:30",
                     "--horizon-days", "7", "--component-type", "plasma")
    assert clear["cells"] == [] and clear["flagged"] == []


def test_unusable_input_exits_2(db: Path) -> None:
    seed_db(db)
    bad_reason = cli_json(db, 2, "--actor", ACTOR, "wastage", "record", "U-BRK",
                          "--id", "W-1", "--reason", "lost")
    assert bad_reason["error"] == "unknown_reason"
    no_actor = cli_json(db, 2, "wastage", "record", "U-BRK", "--id", "W-1",
                        "--reason", "broken")
    assert no_actor["error"] == "blank_actor"
    bad_period = cli_json(db, 2, "wastage", "summary", "--from", "2026-12-31",
                          "--to", "2026-12-01")
    assert bad_period["error"] == "bad_report_range"
    bad_horizon = cli_json(db, 2, "wastage", "expiry-risk", "--horizon-days", "0")
    assert bad_horizon["error"] == "horizon_days_out_of_range"


def test_reads_need_no_actor_but_record_is_role_checked(db: Path) -> None:
    seed_db(db)
    cli_json(db, 0, "--actor", "admin-1", "operator", "add",
             "--actor-name", "admin-1", "--role", "admin")
    cli_json(db, 0, "--actor", "admin-1", "operator", "add",
             "--actor-name", "viewer-1", "--role", "viewer")
    denied = cli_json(db, 1, "--actor", "viewer-1", "wastage", "record", "U-BRK",
                      "--id", "W-1", "--reason", "broken")
    assert denied["error"] == "permission_denied"
    cli_json(db, 0, "--actor", "viewer-1", "wastage", "pareto", *DEC)
    cli_json(db, 1, "--actor", "viewer-1", "wastage", "expiry-risk",
             "--at", "2026-12-24T09:30")
