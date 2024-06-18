"""CLI flows: stock answers, FEFO, sweep, targets, shortages."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from conftest import NOW
from inventory_cli_helpers import NOW_ISO, expect, seed
from veinline.blood import BloodGroup


def test_stock_fefo_expiring_and_sweep(db: Path) -> None:
    seed(db, "U-EARLY", expires_at=NOW + timedelta(days=2))
    seed(db, "U-LATE", blood_group=BloodGroup.A_POS, expires_at=NOW + timedelta(days=9))
    seed(db, "U-STALE", expires_at=NOW - timedelta(hours=1))
    payload = json.loads(expect(db, 0, "stock", "--now", NOW_ISO, actor=None, json=True))
    assert payload["total_available"] == 2
    assert payload["total_expired_awaiting_sweep"] == 1
    assert len(payload["cells"]) == 40
    fefo = expect(
        db,
        0,
        "fefo",
        "--component-type",
        "red_cells",
        "--recipient-group",
        "O-",
        "--now",
        NOW_ISO,
        actor=None,
        json=True,
    )
    assert [u["unit_id"] for u in json.loads(fefo)["units"]] == ["U-EARLY"]
    empty = expect(db, 1, "fefo", "--component-type", "platelets", "--now", NOW_ISO, actor=None)
    assert "no issuable platelets" in empty
    expiring = expect(db, 0, "expiring", "--hours", "72", "--now", NOW_ISO, actor=None, json=True)
    assert [u["unit_id"] for u in json.loads(expiring)["units"]] == ["U-EARLY"]
    swept = expect(db, 0, "sweep", "--now", NOW_ISO, json=True)
    assert json.loads(swept)["swept_unit_ids"] == ["U-STALE"]
    assert "nothing to expire" in expect(db, 0, "sweep", "--now", NOW_ISO)


def set_target(db: Path, units: str) -> str:
    return expect(
        db,
        0,
        "target-set",
        "--component-type",
        "red_cells",
        "--blood-group",
        "O-",
        "--target-units",
        units,
    )


def test_targets_and_shortages_exit_codes(db: Path) -> None:
    seed(db, "U-1")
    expect(db, 2, "shortages", "--now", NOW_ISO, actor=None, json=True)  # no targets yet
    assert "target red_cells O- = 3" in set_target(db, "3")
    targets = json.loads(expect(db, 0, "targets", actor=None, json=True))
    assert targets["targets"] == [
        {"component_type": "red_cells", "blood_group": "O-", "target_units": 3}
    ]
    payload = json.loads(expect(db, 1, "shortages", "--now", NOW_ISO, actor=None, json=True))
    assert payload["status"] == "shortage"
    assert payload["total_shortage"] == 2
    assert payload["cells"][0]["available"] == 1
    set_target(db, "1")
    assert "status balanced" in expect(db, 0, "shortages", "--now", NOW_ISO, actor=None)
