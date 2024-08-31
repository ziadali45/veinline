"""CLI flows: locations and unit placement."""

from __future__ import annotations

import json
from pathlib import Path

from inventory_cli_helpers import NOW_ISO, add_fridge, expect, seed
from veinline.components import ComponentStatus


def test_location_add_defaults_band_and_json(db: Path) -> None:
    added = expect(
        db,
        0,
        "location-add",
        "--id",
        "FRIDGE-1",
        "--name",
        "Main fridge",
        "--kind",
        "refrigerator",
        "--capacity",
        "40",
        json=True,
    )
    location = json.loads(added)["location"]
    assert (location["temp_min_celsius"], location["temp_max_celsius"]) == (2.0, 6.0)
    assert location["status"] == "active"
    assert "FRIDGE-1\trefrigerator\tactive" in expect(db, 0, "location-list", actor=None)
    shown = json.loads(expect(db, 0, "location-show", "FRIDGE-1", actor=None, json=True))
    assert shown["occupancy"] == {
        "quarantined": 0,
        "available": 0,
        "reserved": 0,
        "return_quarantine": 0,
        "discarded": 0,
        "expired": 0,
    }


def test_location_add_operator_set_band_required(db: Path) -> None:
    base = (
        "location-add",
        "--id",
        "QUAR-1",
        "--name",
        "Quarantine",
        "--kind",
        "quarantine_store",
        "--capacity",
        "20",
    )
    out = expect(db, 2, *base, json=True)
    assert json.loads(out)["error"] == "band_required"
    expect(db, 2, *base, "--temp-min", "2")
    expect(db, 0, *base, "--temp-min", "2", "--temp-max", "6")


def test_location_status_flow_and_duplicate(db: Path) -> None:
    add_fridge(db, "FRIDGE-1", "10")
    duplicate = expect(
        db,
        1,
        "location-add",
        "--id",
        "FRIDGE-1",
        "--name",
        "Again",
        "--kind",
        "refrigerator",
        "--capacity",
        "5",
        json=True,
    )
    assert json.loads(duplicate)["error"] == "duplicate_location"
    assert "maintenance" in expect(db, 0, "location-status", "FRIDGE-1", "maintenance")
    listing = expect(db, 0, "location-list", "--status", "maintenance", actor=None, json=True)
    assert json.loads(listing)["count"] == 1
    expect(db, 1, "location-show", "NOPE-1", actor=None)


def test_place_move_history_units_flow(db: Path) -> None:
    add_fridge(db, "FRIDGE-1", "12")
    add_fridge(db, "FRIDGE-2")
    seed(db, "U-1")
    placed = expect(
        db, 0, "place", "U-1", "FRIDGE-1", "--reason", "released", "--at", NOW_ISO, json=True
    )
    movement = json.loads(placed)["movement"]
    assert (movement["from_location_id"], movement["to_location_id"]) == (None, "FRIDGE-1")
    moved = expect(
        db, 0, "move", "U-1", "FRIDGE-2", "--reason", "defrost", "--at", "2026-12-24T12:00"
    )
    assert "FRIDGE-1 -> FRIDGE-2" in moved
    history = json.loads(expect(db, 0, "history", "U-1", actor=None, json=True))
    assert history["count"] == 2
    assert history["movements"][1]["reason"] == "defrost"
    units = json.loads(expect(db, 0, "units", "FRIDGE-2", actor=None, json=True))
    assert [unit["unit_id"] for unit in units["units"]] == ["U-1"]
    assert "holds no units" in expect(db, 0, "units", "FRIDGE-1", actor=None)


def test_place_refusal_exit_code_and_actor_required(db: Path) -> None:
    add_fridge(db, "FRIDGE-1", "20")
    seed(db, "U-HELD", status=ComponentStatus.QUARANTINED)
    out = expect(db, 1, "place", "U-HELD", "FRIDGE-1", "--reason", "early", json=True)
    assert json.loads(out)["error"] == "quarantined_requires_quarantine_store"
    anonymous = expect(
        db, 2, "place", "U-HELD", "FRIDGE-1", "--reason", "early", actor=None, json=True
    )
    assert json.loads(anonymous)["error"] == "blank_actor"
