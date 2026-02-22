"""Fractionation CLI: pool, ship, yield, lookback, pools, show, summary."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from fractionation_helpers import seed_plasma
from veinline.store import Store

POOL_AT = "2026-12-11T09:30"
HOLD_ENDS = "2027-01-30T09:30"


def _seeded(db: Path) -> Path:
    with Store(db) as store:
        seed_plasma(store, 1)
        seed_plasma(store, 2)
    return db


def _pool(db: Path, target: str = "440") -> dict[str, object]:
    return cli_json(db, 1, "--actor", ACTOR, "fractionation", "pool",
                    "--id", "POOL-1", "--target-ml", target, "--at", POOL_AT,
                    "PLS-1", "PLS-2")


def test_pool_payload_exit_1_on_hold_and_shortfall(db: Path) -> None:
    _seeded(db)
    payload = _pool(db)
    assert payload["held"] is True and payload["meets_target"] is True
    assert payload["reason_codes"] == ["inventory_hold"]
    pool = payload["pool"]
    assert isinstance(pool, dict)
    assert pool["plasma_class"] == "recovered" and pool["total_volume_ml"] == 440
    assert pool["shortfall_ml"] == 0 and pool["hold_until"].startswith("2027-01-30")
    assert [member["unit_id"] for member in pool["members"]] == ["PLS-1", "PLS-2"]
    text = cli_text(db, 0, "fractionation", "summary", "--at", POOL_AT)
    assert "held 1" in text and "in order" in text
    summary = cli_json(db, 0, "fractionation", "summary", "--at", POOL_AT)
    assert summary["needs_attention"] is False and summary["recovered_volume_ml"] == 440


def test_pool_shortfall_and_ship_hold_then_ship(db: Path) -> None:
    _seeded(db)
    payload = _pool(db, target="500")
    assert payload["reason_codes"] == ["pool_shortfall", "inventory_hold"]
    pool = payload["pool"]
    assert isinstance(pool, dict) and pool["shortfall_ml"] == 60
    assert pool["fill_fraction"]["fraction"] == "22/25"
    summary = cli_json(db, 1, "fractionation", "summary", "--at", POOL_AT)
    assert summary["needs_attention"] is True and summary["shortfall_ml"] == 60
    held = cli_json(db, 1, "--actor", ACTOR, "fractionation", "ship",
                    "--id", "SHIP-1", "--pool", "POOL-1",
                    "--fractionator", "Fractionator Ltd", "--celsius", "-25",
                    "--at", "2027-01-30T09:29")
    assert held["shipped"] is False and held["shipment"] is None
    assert held["reason_codes"] == ["inventory_hold"]
    warm = cli_json(db, 1, "--actor", ACTOR, "fractionation", "ship",
                    "--id", "SHIP-1", "--pool", "POOL-1",
                    "--fractionator", "Fractionator Ltd", "--celsius", "-19.9",
                    "--at", HOLD_ENDS)
    assert warm["error"] == "shipment_too_warm"
    shipped = cli_json(db, 0, "--actor", ACTOR, "fractionation", "ship",
                       "--id", "SHIP-1", "--pool", "POOL-1",
                       "--fractionator", "Fractionator Ltd", "--celsius", "-25.5",
                       "--at", HOLD_ENDS)
    assert shipped["shipped"] is True
    assert shipped["shipment"]["celsius"] == "-51/2"
    assert shipped["pool"]["status"] == "shipped"


def test_fractionation_input_errors_exit_2(db: Path) -> None:
    _seeded(db)
    assert_blank_actor(db, "fractionation", "pool", "--id", "POOL-1",
                       "--target-ml", "440", "PLS-1")
    bad = cli_json(db, 2, "--actor", ACTOR, "fractionation", "pool",
                   "--id", "POOL-1", "--target-ml", "0", "--at", POOL_AT, "PLS-1")
    assert bad["error"] == "target_volume_ml_out_of_range"
    missing = cli_json(db, 1, "--actor", ACTOR, "fractionation", "ship",
                       "--id", "SHIP-1", "--pool", "POOL-404",
                       "--fractionator", "Fractionator Ltd", "--celsius", "-25")
    assert missing["error"] == "pool_not_found"
