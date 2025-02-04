"""CLI: consumables receive, lots, issue, waste, adjust, low-stock."""

from __future__ import annotations

from pathlib import Path

from conftest import cli_json, cli_text

ACTOR_ARGS = ("--actor", "tech-1")


def receive(db: Path, lot_id: str, lot_number: str, quantity: str, expiry: str,
            *extra: str) -> dict[str, object]:
    return cli_json(db, 0, *ACTOR_ARGS, "consumables", "receive", "--id", lot_id,
                    "--item-type", "bag", "--lot-number", lot_number, "--expiry", expiry,
                    "--quantity", quantity, "--storage-band", "ambient",
                    "--at", "2026-12-20T08:00", *extra)


def plan_session(db: Path) -> None:
    cli_json(db, 0, *ACTOR_ARGS, "session", "add", "--id", "S-1", "--site", "North Hall",
             "--date", "2026-12-24", "--starts-at", "2026-12-24T09:00",
             "--ends-at", "2026-12-24T17:00", "--capacity", "40", "--lead", "tech-1")


def test_receive_and_lots_round_trip(db: Path) -> None:
    payload = receive(db, "LOT-1", "BAG-2026-114", "40", "2027-06-30",
                      "--par-level", "50", "--reason", "delivery note 114")
    lot = payload["lot"]
    assert isinstance(lot, dict)
    assert lot["item_type"] == "bag" and lot["quantity"] == 40 and lot["status"] == "in_stock"
    listed = cli_json(db, 0, "consumables", "lots", "--on", "2026-12-24")
    assert listed["count"] == 1
    lots = listed["lots"]
    assert isinstance(lots, list) and lots[0]["effective_status"] == "in_stock"
    text = cli_text(db, 0, "consumables", "lots", "--on", "2027-07-01")
    assert "expired" in text and "expires 2027-06-30" in text


def test_issue_to_session_fefo_and_low_stock_exit_1(db: Path) -> None:
    plan_session(db)
    receive(db, "LOT-1", "BAG-1", "10", "2027-01-31", "--par-level", "25")
    receive(db, "LOT-2", "BAG-2", "20", "2027-06-30")
    issued = cli_json(db, 0, *ACTOR_ARGS, "consumables", "issue", "--item-type", "bag",
                      "--quantity", "15", "--session", "S-1", "--at", "2026-12-24T09:30")
    movements = issued["movements"]
    assert isinstance(movements, list)
    assert [(m["lot_id"], m["quantity_delta"]) for m in movements] == [
        ("LOT-1", -10), ("LOT-2", -5)]
    report = cli_json(db, 1, "consumables", "low-stock", "--on", "2026-12-24")
    assert report["low_count"] == 1
    items = report["items"]
    assert isinstance(items, list)
    assert items[0]["available"] == 15 and items[0]["deficit"] == 10
    assert items[0]["is_low"] is True
    text = cli_text(db, 1, "consumables", "low-stock", "--on", "2026-12-24")
    assert "LOW deficit 10" in text


def test_low_stock_ok_and_unmanaged_exit_0(db: Path) -> None:
    assert cli_json(db, 0, "consumables", "low-stock", "--on", "2026-12-24")["count"] == 0
    receive(db, "LOT-1", "BAG-1", "60", "2027-06-30", "--par-level", "50")
    report = cli_json(db, 0, "consumables", "low-stock", "--on", "2026-12-24")
    assert report["low_count"] == 0


def test_expired_issue_refusal_exits_1(db: Path) -> None:
    plan_session(db)
    receive(db, "LOT-1", "BAG-1", "30", "2026-12-31")
    payload = cli_json(db, 1, *ACTOR_ARGS, "consumables", "issue", "--item-type", "bag",
                       "--quantity", "10", "--session", "S-1", "--at", "2027-01-05T09:30")
    assert payload["error"] == "expired_lot_cannot_issue"
    lots = cli_json(db, 0, "consumables", "lots", "--on", "2027-01-05")["lots"]
    assert isinstance(lots, list) and lots[0]["quantity"] == 30


def test_waste_and_adjust_payloads(db: Path) -> None:
    receive(db, "LOT-1", "BAG-1", "10", "2027-06-30")
    wasted = cli_json(db, 0, *ACTOR_ARGS, "consumables", "waste", "LOT-1", "--quantity", "3",
                      "--reason", "torn packaging", "--at", "2026-12-24T10:00")
    movement, lot = wasted["movement"], wasted["lot"]
    assert isinstance(movement, dict) and isinstance(lot, dict)
    assert movement["kind"] == "waste" and lot["quantity"] == 7
    adjusted = cli_json(db, 0, *ACTOR_ARGS, "consumables", "adjust", "LOT-1", "--delta", "-2",
                        "--reason", "stocktake", "--at", "2026-12-24T11:00")
    adjusted_lot = adjusted["lot"]
    assert isinstance(adjusted_lot, dict) and adjusted_lot["quantity"] == 5


def test_invalid_input_and_missing_actor_exit_2(db: Path) -> None:
    bad_type = cli_json(db, 2, *ACTOR_ARGS, "consumables", "receive", "--id", "LOT-1",
                        "--item-type", "gloves", "--lot-number", "G-1", "--expiry", "2027-06-30",
                        "--quantity", "10", "--storage-band", "ambient")
    assert bad_type["error"] == "unknown_item_type"
    no_actor = cli_json(db, 2, "consumables", "receive", "--id", "LOT-1", "--item-type", "bag",
                        "--lot-number", "BAG-1", "--expiry", "2027-06-30", "--quantity", "10",
                        "--storage-band", "ambient")
    assert no_actor["error"] == "blank_actor"
    unknown_lot = cli_json(db, 1, *ACTOR_ARGS, "consumables", "waste", "LOT-404",
                           "--quantity", "1", "--reason", "torn")
    assert unknown_lot["error"] == "lot_not_found"
