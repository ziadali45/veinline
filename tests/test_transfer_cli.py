"""Transfer CLI: suggestions, targets, requests, exit-code contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR, cli_json, cli_text
from transfer_helpers import seed_sites, stock
from veinline.store import Store

AT = "2026-12-24T09:30"
CELL = ("--component-type", "red_cells", "--blood-group", "O-")
ROUTE = ("--from", "NORTH", "--to", "SOUTH")


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    """Database with both sites, a box, quarantine, and U-1..U-3 stocked."""
    path = tmp_path / "service.db"
    with Store(path) as store:
        seed_sites(store)
        for index in range(3):
            stock(store, f"U-{index + 1}", days=10 + index)
    return path


def set_targets(db: Path) -> None:
    for location, target in (("NORTH", "1"), ("SOUTH", "3")):
        cli_json(db, 0, "--actor", ACTOR, "transfer", "target", "--location", location,
                 *CELL, "--target-units", target)


def test_target_and_targets_round_trip(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, "transfer", "target", "--location", "NORTH",
                       *CELL, "--target-units", "4")
    assert payload["site_target"] == {
        "location_id": "NORTH", "component_type": "red_cells", "blood_group": "O-",
        "target_units": 4}
    targets_listing = cli_json(db, 0, "transfer", "targets")
    assert targets_listing["count"] == 1
    text = cli_text(db, 0, "transfer", "targets", "--location", "NORTH")
    assert text == "NORTH\tred_cells O-\ttarget 4\n"


def test_suggest_exact_move_and_exit_codes(db: Path) -> None:
    empty = cli_json(db, 1, "transfer", "suggest", "--at", AT)
    assert empty == {"suggestions": [], "count": 0}
    assert cli_text(db, 1, "transfer", "suggest", "--at", AT) == "no transfer suggestions\n"
    set_targets(db)
    payload = cli_json(db, 0, "transfer", "suggest", "--at", AT)
    assert payload["count"] == 1
    suggestions = payload["suggestions"]
    assert isinstance(suggestions, list)
    assert suggestions[0] == {
        "source": {"site_target": {"location_id": "NORTH", "component_type": "red_cells",
                                   "blood_group": "O-", "target_units": 1}, "available": 3},
        "destination": {"site_target": {"location_id": "SOUTH", "component_type": "red_cells",
                                        "blood_group": "O-", "target_units": 3},
                        "available": 0},
        "quantity": 2}
    text = cli_text(db, 0, "transfer", "suggest", "--at", AT, "--blood-group", "O-")
    assert text == "NORTH -> SOUTH\t2 red_cells O-\tsource 3/1 destination 0/3\n"
    cli_json(db, 1, "transfer", "suggest", "--at", AT, "--component-type", "plasma")


def test_request_list_show_round_trip(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, "transfer", "request", "--id", "TR-1",
                       *ROUTE, *CELL, "--quantity", "2", "--urgency", "urgent",
                       "--notes", "rebalance", "--at", AT)
    transfer = payload["transfer"]
    assert isinstance(transfer, dict)
    assert transfer["status"] == "requested" and transfer["quantity"] == 2
    assert transfer["requested_by"] == ACTOR and transfer["notes"] == "rebalance"
    transfers_listing = cli_json(db, 0, "transfer", "list", "--status", "requested",
                                 "--to", "SOUTH")
    assert transfers_listing["count"] == 1
    shown = cli_json(db, 0, "transfer", "show", "TR-1")
    assert shown["units"] == []
    text = cli_text(db, 0, "transfer", "show", "TR-1")
    assert text == "TR-1\trequested\t2 red_cells O-\tNORTH -> SOUTH\turgent\n"


def test_request_input_errors_exit_2_and_conflicts_exit_1(db: Path) -> None:
    bad_group = cli_json(db, 2, "--actor", ACTOR, "transfer", "request", "--id", "TR-1",
                         "--from", "NORTH", "--to", "SOUTH", "--component-type", "red_cells",
                         "--blood-group", "X-", "--quantity", "1", "--at", AT)
    assert bad_group["error"] == "unknown_blood_group"
    same_site = cli_json(db, 2, "--actor", ACTOR, "transfer", "request", "--id", "TR-1",
                         "--from", "NORTH", "--to", "NORTH", *CELL,
                         "--quantity", "1", "--at", AT)
    assert same_site["error"] == "transfer_same_location"
    missing = cli_json(db, 1, "transfer", "show", "TR-404")
    assert missing["error"] == "transfer_not_found"
    no_actor = cli_json(db, 2, "transfer", "request", "--id", "TR-2", "--from", "NORTH",
                        "--to", "SOUTH", *CELL, "--quantity", "1", "--at", AT)
    assert no_actor["error"] == "blank_actor"


def request_cli(db: Path, *, quantity: str = "2") -> None:
    cli_json(db, 0, "--actor", ACTOR, "transfer", "request", "--id", "TR-1",
             *ROUTE, *CELL, "--quantity", quantity, "--at", AT)


def approve_cli(db: Path) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, "transfer", "approve", "TR-1", "--at", AT)


def pick_cli(db: Path, *extra: str) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT, *extra)


def dispatch_cli(db: Path) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, "transfer", "dispatch", "TR-1", "--box", "BOX-1",
                    "--at", "2026-12-24T11:30")


def test_full_transfer_flow_through_cli(db: Path) -> None:
    request_cli(db)
    approved = approve_cli(db)
    assert approved["transfer"]["status"] == "approved"  # type: ignore[index]
    picked = pick_cli(db, "--transit-hours", "6")
    units = picked["units"]
    assert isinstance(units, list)
    assert [unit["unit_id"] for unit in units] == ["U-1", "U-2"]
    dispatched = dispatch_cli(db)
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
    request_cli(db)
    approve_cli(db)
    pick_cli(db, "--arrives-at", "2026-12-24T15:30")
    dispatch_cli(db)
    payload = cli_json(db, 1, "--actor", ACTOR, "transfer", "receive", "TR-1",
                       "--received", "U-1", "--damaged", "U-2", "--quarantine", "QUAR-1",
                       "--at", "2026-12-24T15:30")
    assert payload["reconciliation"] == {
        "received": ["U-1"], "damaged": ["U-2"], "short": [], "complete": False}
    assert payload["transfer"]["status"] == "short_received"  # type: ignore[index]


def test_cancel_and_pick_conflicts_exit_1(db: Path) -> None:
    request_cli(db, quantity="4")
    short_pick = cli_json(db, 1, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT)
    assert short_pick["error"] == "transfer_transition_forbidden"
    approve_cli(db)
    insufficient = cli_json(db, 1, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT)
    assert insufficient["error"] == "insufficient_transfer_stock"
    cancelled = cli_text(db, 0, "--actor", ACTOR, "transfer", "cancel", "TR-1",
                         "--reason", "south recovered", "--at", AT)
    assert cancelled == "TR-1\tcancelled\t4 red_cells O-\tNORTH -> SOUTH\troutine\n"
    bad_transit = cli_json(db, 2, "--actor", ACTOR, "transfer", "pick", "TR-1", "--at", AT,
                           "--transit-hours", "-1")
    assert bad_transit["error"] == "transit_hours_out_of_range"
