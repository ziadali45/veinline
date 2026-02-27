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
        for n in (1, 2):
            seed_plasma(store, n)
    return db


def _seed_one(db: Path, n: int, **kwargs: object) -> None:
    with Store(db) as store:
        seed_plasma(store, n, **kwargs)  # type: ignore[arg-type]


def _ship(db: Path, expect: int, *, pool: str = "POOL-1",
          celsius: str = "-25", at: str = HOLD_ENDS) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "fractionation", "ship",
                    "--id", "SHIP-1", "--pool", pool,
                    "--fractionator", "Fractionator Ltd",
                    "--celsius", celsius, "--at", at)


def _entry(payload: dict[str, object]) -> dict[str, object]:
    pool = payload["pool"]
    assert isinstance(pool, dict)
    return pool


def _pool(db: Path, target: str = "440") -> dict[str, object]:
    return cli_json(db, 1, "--actor", ACTOR, "fractionation", "pool",
                    "--id", "POOL-1", "--target-ml", target, "--at", POOL_AT,
                    "PLS-1", "PLS-2")


def test_pool_payload_exit_1_on_hold_and_shortfall(db: Path) -> None:
    _seeded(db)
    payload = _pool(db)
    assert payload["held"] is True and payload["meets_target"] is True
    assert payload["reason_codes"] == ["inventory_hold"]
    pool = _entry(payload)
    assert pool["plasma_class"] == "recovered"
    assert pool["total_volume_ml"] == 440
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
    pool = _entry(payload)
    assert pool["shortfall_ml"] == 60
    assert pool["fill_fraction"]["fraction"] == "22/25"
    summary = cli_json(db, 1, "fractionation", "summary", "--at", POOL_AT)
    assert summary["needs_attention"] is True and summary["shortfall_ml"] == 60
    held = _ship(db, 1, at="2027-01-30T09:29")
    assert held["shipped"] is False and held["shipment"] is None
    assert held["reason_codes"] == ["inventory_hold"]
    warm = _ship(db, 1, celsius="-19.9")
    assert warm["error"] == "shipment_too_warm"
    shipped = _ship(db, 0, celsius="-25.5")
    assert shipped["shipped"] is True
    assert shipped["shipment"]["celsius"] == "-51/2"
    assert shipped["pool"]["status"] == "shipped"


def test_fractionation_input_errors_exit_2(db: Path) -> None:
    _seeded(db)
    assert_blank_actor(db, "fractionation", "pool", "--id", "POOL-1", "--target-ml", "440", "PLS-1")
    bad = cli_json(db, 2, "--actor", ACTOR, "fractionation", "pool",
                   "--id", "POOL-1", "--target-ml", "0", "--at", POOL_AT, "PLS-1")
    assert bad["error"] == "target_volume_ml_out_of_range"
    missing = _ship(db, 1, pool="POOL-404")
    assert missing["error"] == "pool_not_found"


def _shipped(db: Path) -> None:
    _seeded(db)
    _pool(db)
    _ship(db, 0)


def test_yield_show_and_pools_commands(db: Path) -> None:
    _shipped(db)
    payload = cli_json(db, 0, "--actor", ACTOR, "fractionation", "yield",
                       "--id", "Y-1", "--pool", "POOL-1", "--product", "albumin",
                       "--actual", "8.8", "--at", "2027-03-01T09:30")
    assert payload["in_band"] is True
    assert payload["yield"]["recovery"] == "4/5"
    assert payload["yield"]["recovery_fraction"]["decimal"] == "0.8"
    low = cli_json(db, 1, "--actor", ACTOR, "fractionation", "yield",
                   "--id", "Y-2", "--pool", "POOL-1",
                   "--product", "immunoglobulin", "--actual", "1",
                   "--at", "2027-03-01T09:30")
    assert low["in_band"] is False and low["yield"]["standing"] == "low"
    shown = cli_json(db, 0, "fractionation", "show", "POOL-1")
    assert shown["shipment"]["shipment_id"] == "SHIP-1"
    assert [item["yield_id"] for item in shown["yields"]] == ["Y-1", "Y-2"]
    listed = cli_json(db, 0, "fractionation", "pools", "--status", "shipped")
    assert listed["count"] == 1 and listed["pools"][0]["pool_id"] == "POOL-1"
    empty = cli_text(db, 0, "fractionation", "pools", "--plasma-class", "source")
    assert empty.strip() == "no fractionation pools"
    bad = cli_json(db, 2, "--actor", ACTOR, "fractionation", "yield",
                   "--id", "Y-3", "--pool", "POOL-1", "--product", "albumin",
                   "--actual", "lots")
    assert bad["error"] == "bad_actual"


def test_lookback_command_recalls_shipped_pool(db: Path) -> None:
    _shipped(db)
    payload = cli_json(db, 1, "--actor", ACTOR, "fractionation", "lookback",
                       "DON-1", "--at", "2027-02-15T09:30")
    assert payload["affected"] is True and payload["count"] == 1
    assert payload["cases"][0]["pool_status"] == "recalled"
    assert payload["exposures"][0]["implicated_units"] == ["PLS-1"]
    assert payload["exposures"][0]["exposed_units"] == ["PLS-2"]
    assert payload["exposures"][0]["exposure_fraction"]["fraction"] == "1/2"
    _seed_one(db, 9)
    clean = cli_json(db, 0, "--actor", ACTOR, "fractionation", "lookback",
                     "DON-9", "--at", "2027-02-15T09:30")
    assert clean["affected"] is False and clean["count"] == 0
    assert_blank_actor(db, "fractionation", "lookback", "DON-2")


def test_source_pool_after_hold_exits_zero(db: Path) -> None:
    _seed_one(db, 1, donation_type="plasma_apheresis", volume_ml=600)
    payload = cli_json(db, 0, "--actor", ACTOR, "fractionation", "pool",
                       "--id", "POOL-S", "--target-ml", "600",
                       "--at", "2027-02-01T09:30", "PLS-1")
    assert payload["held"] is False and payload["reason_codes"] == []
    assert payload["pool"]["plasma_class"] == "source"
    assert payload["pool"]["members"][0]["grade"] == "fresh_frozen"
    summary = cli_json(db, 0, "fractionation", "summary", "--at", "2027-02-01T09:30")
    assert summary["source_volume_ml"] == 600 and summary["held_pools"] == 0
