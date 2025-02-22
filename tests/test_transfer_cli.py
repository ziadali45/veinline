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


def request_two(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "transfer", "request", "--id", "TR-1",
             "--from", "NORTH", "--to", "SOUTH", "--component-type", "red_cells",
             "--blood-group", "O-", "--quantity", "2", "--at", AT)


def test_full_transfer_flow_through_cli(db: Path) -> None:
    seeded_db(db)
    request_two(db)
    approved = cli_json(db, 0, "--actor", "lead-1", "transfer", "approve", "TR-1", "--at", AT)
    assert approved["transfer"]["status"] == "approved"  # type: ignore[index]
    picked = cli_json(db, 0, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT,
                      "--transit-hours", "6")
    units = picked["units"]
    assert isinstance(units, list)
    assert [unit["unit_id"] for unit in units] == ["U-1", "U-2"]
    dispatched = cli_json(db, 0, "--actor", ACTOR, "transfer", "dispatch", "TR-1",
                          "--box", "BOX-1", "--handed-to", "courier-7",
                          "--at", "2026-12-24T11:30")
    assert dispatched["transfer"]["status"] == "in_transit"  # type: ignore[index]
    received = cli_json(db, 0, "--actor", "south-tech", "transfer", "receive", "TR-1",
                        "--received", "U-1,U-2", "--at", "2026-12-24T15:30")
    assert received["reconciliation"] == {
        "received": ["U-1", "U-2"], "damaged": [], "short": [], "complete": True}
    assert received["transfer"]["status"] == "received"  # type: ignore[index]
    shown = cli_text(db, 0, "transfer", "show", "TR-1")
    assert shown == ("TR-1\treceived\t2 red_cells O-\tNORTH -> SOUTH\troutine\n"
                     "U-1\treceived\nU-2\treceived\n")


def test_short_receipt_exits_1_with_payload(db: Path) -> None:
    seeded_db(db)
    request_two(db)
    cli_json(db, 0, "--actor", ACTOR, "transfer", "approve", "TR-1", "--at", AT)
    cli_json(db, 0, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT,
             "--arrives-at", "2026-12-24T15:30")
    cli_json(db, 0, "--actor", ACTOR, "transfer", "dispatch", "TR-1", "--box", "BOX-1",
             "--at", "2026-12-24T11:30")
    payload = cli_json(db, 1, "--actor", ACTOR, "transfer", "receive", "TR-1",
                       "--received", "U-1", "--damaged", "U-2", "--quarantine", "QUAR-1",
                       "--at", "2026-12-24T15:30")
    assert payload["reconciliation"] == {
        "received": ["U-1"], "damaged": ["U-2"], "short": [], "complete": False}
    assert payload["transfer"]["status"] == "short_received"  # type: ignore[index]


def test_cancel_and_pick_conflicts_exit_1(db: Path) -> None:
    seeded_db(db, units=1)
    request_two(db)
    short_pick = cli_json(db, 1, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT)
    assert short_pick["error"] == "transfer_transition_forbidden"
    cli_json(db, 0, "--actor", ACTOR, "transfer", "approve", "TR-1", "--at", AT)
    insufficient = cli_json(db, 1, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT)
    assert insufficient["error"] == "insufficient_transfer_stock"
    cancelled = cli_text(db, 0, "--actor", ACTOR, "transfer", "cancel", "TR-1",
                         "--reason", "south recovered", "--at", AT)
    assert cancelled == "TR-1\tcancelled\t2 red_cells O-\tNORTH -> SOUTH\troutine\n"
    bad_transit = cli_json(db, 2, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT,
                           "--transit-hours", "-1")
    assert bad_transit["error"] == "transit_hours_out_of_range"
