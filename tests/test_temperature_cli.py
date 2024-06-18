"""CLI flows: temperature readings, excursions, quality holds."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from conftest import NOW
from inventory_cli_helpers import NOW_ISO, add_fridge, expect, seed
from veinline.blood import BloodGroup, ComponentType


def test_temperature_record_excursions_and_flag(db: Path) -> None:
    add_fridge(db, "FRIDGE-1", "8")
    seed(db, "U-1")
    expect(db, 0, "place", "U-1", "FRIDGE-1", "--reason", "released", "--at", NOW_ISO)
    for offset, celsius in ((30, "4.0"), (60, "8.0"), (90, "8.5"), (120, "4.0")):
        at = (NOW + timedelta(minutes=offset)).isoformat()
        expect(db, 0, "temperature-record", "FRIDGE-1", "--celsius", celsius, "--at", at)
    listing = expect(db, 0, "temperature-list", "FRIDGE-1", actor=None, json=True)
    assert json.loads(listing)["count"] == 4
    excursions = json.loads(expect(db, 1, "excursions", "FRIDGE-1", actor=None, json=True))
    assert len(excursions["excursions"]) == 1
    only = excursions["excursions"][0]
    assert (only["direction"], only["reading_count"]) == ("above", 2)
    assert only["max_deviation_celsius"] == 2.5
    flag_at = (NOW + timedelta(hours=4)).isoformat()
    held = expect(
        db, 0, "flag-excursion", "FRIDGE-1", "--at", flag_at, actor="quality-1", json=True
    )
    assert json.loads(held)["held_unit_ids"] == ["U-1"]
    stock = json.loads(expect(db, 0, "stock", "--now", NOW_ISO, actor=None, json=True))
    assert stock["total_quarantined"] == 1


def test_excursions_none_exit_zero_and_bad_input(db: Path) -> None:
    add_fridge(db, "FRIDGE-1")
    expect(db, 0, "temperature-record", "FRIDGE-1", "--celsius", "4.0", "--at", NOW_ISO)
    assert "no excursions" in expect(db, 0, "excursions", "FRIDGE-1", actor=None)
    out = expect(db, 2, "temperature-record", "FRIDGE-1", "--celsius", "98.6", json=True)
    assert json.loads(out)["error"] == "celsius_out_of_range"
    out = expect(
        db,
        2,
        "fefo",
        "--component-type",
        "red_cells",
        "--recipient-group",
        "X+",
        actor=None,
        json=True,
    )
    assert json.loads(out)["error"] == "unknown_blood_group"
    seed(db, "P-1", component_type=ComponentType.PLASMA, blood_group=BloodGroup.AB_POS)
    fefo = expect(db, 0, "fefo", "--component-type", "plasma", "--now", NOW_ISO, actor=None)
    assert "P-1" in fefo
