"""Inventory optimisation CLI: payloads and exit contract."""
from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from test_inventory_opt_store import seed_cell
from veinline.store import Store
from wastage_helpers import seed_wastage_unit

PAR = ("inventory-opt", "par", "--id", "POL-1", "--component-type", "red_cells",
       "--blood-group", "O-", "--history-days", "4", "--lead-days", "2",
       "--review-days", "3", "--at", "2026-12-24T09:30")


def seed_db(db: Path) -> None:
    with Store(db) as store:
        seed_cell(store)


def test_par_below_par_exits_1_with_exact_payload(db: Path) -> None:
    seed_db(db)
    payload = cli_json(db, 1, "--actor", ACTOR, *PAR)
    policy = payload["policy"]
    assert isinstance(policy, dict)
    assert (policy["order_up_to"], policy["reorder_point"]) == (9, 5)
    assert policy["below_par"] is True and policy["shortfall_units"] == 5
    mean = policy["mean_daily"]
    assert isinstance(mean, dict) and mean["fraction"] == "1"
    substitution = payload["substitution"]
    assert isinstance(substitution, dict) and substitution["incompatible_units"] == 3
    cover = substitution["total_cover_days"]
    assert isinstance(cover, dict) and cover["fraction"] == "4"
    text = cli_text(db, 1, "--actor", ACTOR, *PAR)  # duplicate: conflict
    assert "duplicate_policy" in text


def test_simulate_and_age_exit_contract(db: Path) -> None:
    seed_db(db)
    cli_json(db, 1, "--actor", ACTOR, *PAR)
    run = cli_json(db, 0, "--actor", ACTOR, "inventory-opt", "simulate", "POL-1",
                   "--id", "SIM-1", "--shelf-life-days", "35",
                   "--at", "2026-12-24T09:30")
    simulation = run["simulation"]
    assert isinstance(simulation, dict) and simulation["unmet_units"] == 0
    fill = simulation["fill_rate"]
    assert isinstance(fill, dict) and fill["fraction"] == "1"
    assert isinstance(run["trace"], list) and len(run["trace"]) == 4
    stockout = cli_json(db, 1, "--actor", ACTOR, "inventory-opt", "simulate",
                        "POL-1", "--id", "SIM-2", "--shelf-life-days", "35",
                        "--opening-units", "0", "--at", "2026-12-24T09:30")
    short = stockout["simulation"]
    assert isinstance(short, dict) and short["unmet_units"] == 4
    age = cli_json(db, 0, "inventory-opt", "age", "--at", "2026-12-24T09:30",
                   "--component-type", "red_cells", "--blood-group", "O-")
    cells = age["cells"]
    assert isinstance(cells, list) and cells[0]["buckets"]["mid"] == 4
    with Store(db) as store:
        seed_wastage_unit(store, "U-OLD", collected_days_ago=40, expires_in_days=-5)
    flagged = cli_json(db, 1, "inventory-opt", "age", "--at", "2026-12-24T09:30")
    assert flagged["expired_unit_ids"] == ["U-OLD"]


def test_unusable_input_and_actor_contract(db: Path) -> None:
    seed_db(db)
    assert_blank_actor(db, *PAR)
    bad_level = cli_json(db, 2, "--actor", ACTOR, *PAR, "--service-level", "96")
    assert bad_level["error"] == "unknown_service_level"
    bad_text = cli_json(db, 2, "--actor", ACTOR, *PAR, "--service-level", "high")
    assert bad_text["error"] == "bad_service_level"
    unknown = cli_json(db, 1, "--actor", ACTOR, "inventory-opt", "simulate",
                       "POL-9", "--id", "SIM-1", "--shelf-life-days", "35")
    assert unknown["error"] == "policy_not_found"


def test_reads_need_no_actor_but_writes_are_role_checked(db: Path) -> None:
    seed_db(db)
    cli_json(db, 0, "--actor", "admin-1", "operator", "add",
             "--actor-name", "admin-1", "--role", "admin")
    cli_json(db, 0, "--actor", "admin-1", "operator", "add",
             "--actor-name", "viewer-1", "--role", "viewer")
    denied = cli_json(db, 1, "--actor", "viewer-1", *PAR)
    assert denied["error"] == "permission_denied"
    cli_json(db, 0, "--actor", "viewer-1", "inventory-opt", "age",
             "--at", "2026-12-24T09:30")
    # 97.5% parses exactly to 39/40 and is a tabulated level.
    payload = cli_json(db, 1, "--actor", "admin-1", *PAR,
                       "--service-level", "97.5")
    policy = payload["policy"]
    assert isinstance(policy, dict)
    level = policy["service_level"]
    assert isinstance(level, dict) and level["fraction"] == "39/40"
    denied_sim = cli_json(db, 1, "--actor", "viewer-1", "inventory-opt",
                          "simulate", "POL-1", "--id", "SIM-1",
                          "--shelf-life-days", "35")
    assert denied_sim["error"] == "permission_denied"
    assert "freshness" in cli_text(db, 0, "inventory-opt", "age",
                                   "--at", "2026-12-24T09:30")
