"""Transfer CLI: suggestions, targets, requests, exit-code contract."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from transfer_helpers import seed_sites, stock
from veinline.store import Store

AT = "2026-12-24T09:30"


def seeded_db(db: Path, *, units: int = 3) -> Path:
    with Store(db) as store:
        seed_sites(store)
        for index in range(units):
            stock(store, f"U-{index + 1}", days=10 + index)
    return db


def set_targets(db: Path) -> None:
    for location, target in (("NORTH", "1"), ("SOUTH", "3")):
        cli_json(db, 0, "--actor", ACTOR, "transfer", "target", "--location", location,
                 "--component-type", "red_cells", "--blood-group", "O-",
                 "--target-units", target)


def test_target_and_targets_round_trip(db: Path) -> None:
    seeded_db(db)
    payload = cli_json(db, 0, "--actor", ACTOR, "transfer", "target", "--location", "NORTH",
                       "--component-type", "red_cells", "--blood-group", "O-",
                       "--target-units", "4")
    assert payload["site_target"] == {
        "location_id": "NORTH", "component_type": "red_cells", "blood_group": "O-",
        "target_units": 4}
    listing = cli_json(db, 0, "transfer", "targets")
    assert listing["count"] == 1
    text = cli_text(db, 0, "transfer", "targets", "--location", "NORTH")
    assert text == "NORTH\tred_cells O-\ttarget 4\n"


def test_suggest_exact_move_and_exit_codes(db: Path) -> None:
    seeded_db(db)
    empty = cli_json(db, 1, "transfer", "suggest", "--at", AT)
    assert empty == {"suggestions": [], "count": 0}
    assert cli_text(db, 1, "transfer", "suggest", "--at", AT) == "no transfer suggestions\n"
    set_targets(db)
    payload = cli_json(db, 0, "transfer", "suggest", "--at", AT)
    assert payload["count"] == 1
    suggestions = payload["suggestions"]
    assert isinstance(suggestions, list)
    assert suggestions[0] == {
        "from_location_id": "NORTH", "to_location_id": "SOUTH", "component_type": "red_cells",
        "blood_group": "O-", "quantity": 2, "from_available": 3, "from_target": 1,
        "to_available": 0, "to_target": 3}
    text = cli_text(db, 0, "transfer", "suggest", "--at", AT, "--blood-group", "O-")
    assert text == "NORTH -> SOUTH\t2 red_cells O-\tsource 3/1 destination 0/3\n"
    cli_json(db, 1, "transfer", "suggest", "--at", AT, "--component-type", "plasma")


def test_request_list_show_round_trip(db: Path) -> None:
    seeded_db(db)
    payload = cli_json(db, 0, "--actor", ACTOR, "transfer", "request", "--id", "TR-1",
                       "--from", "NORTH", "--to", "SOUTH", "--component-type", "red_cells",
                       "--blood-group", "O-", "--quantity", "2", "--urgency", "urgent",
                       "--notes", "rebalance", "--at", AT)
    transfer = payload["transfer"]
    assert isinstance(transfer, dict)
    assert transfer["status"] == "requested" and transfer["quantity"] == 2
    assert transfer["requested_by"] == ACTOR and transfer["notes"] == "rebalance"
    listing = cli_json(db, 0, "transfer", "list", "--status", "requested", "--to", "SOUTH")
    assert listing["count"] == 1
    shown = cli_json(db, 0, "transfer", "show", "TR-1")
    assert shown["units"] == []
    text = cli_text(db, 0, "transfer", "show", "TR-1")
    assert text == "TR-1\trequested\t2 red_cells O-\tNORTH -> SOUTH\turgent\n"


def test_request_input_errors_exit_2_and_conflicts_exit_1(db: Path) -> None:
    seeded_db(db)
    bad_group = cli_json(db, 2, "--actor", ACTOR, "transfer", "request", "--id", "TR-1",
                         "--from", "NORTH", "--to", "SOUTH", "--component-type", "red_cells",
                         "--blood-group", "X-", "--quantity", "1", "--at", AT)
    assert bad_group["error"] == "unknown_blood_group"
    same_site = cli_json(db, 2, "--actor", ACTOR, "transfer", "request", "--id", "TR-1",
                         "--from", "NORTH", "--to", "NORTH", "--component-type", "red_cells",
                         "--blood-group", "O-", "--quantity", "1", "--at", AT)
    assert same_site["error"] == "transfer_same_location"
    missing = cli_json(db, 1, "transfer", "show", "TR-404")
    assert missing["error"] == "transfer_not_found"
    no_actor = cli_json(db, 2, "transfer", "request", "--id", "TR-2", "--from", "NORTH",
                        "--to", "SOUTH", "--component-type", "red_cells", "--blood-group", "O-",
                        "--quantity", "1", "--at", AT)
    assert no_actor["error"] == "blank_actor"
