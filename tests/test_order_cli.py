"""Hospital, order, and dispatch commands through the real CLI."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from order_helpers import make_transport_box, seed_available_unit
from veinline.store import Store

AT = "2026-12-24T11:00"


def seed_stock(db: Path) -> None:
    with Store(db) as store:
        seed_available_unit(store, "U-1", group="A+")
        make_transport_box(store)


def add_hospital(db: Path, name: str) -> None:
    cli_text(db, 0, "--actor", ACTOR, "hospital", "add", "--id", "H-1", "--name", name)


def place_attempt(
    db: Path,
    expected: int,
    *,
    hospital_id: str,
    line: str,
    placed_by: str = "lab",
    urgency: str = "routine",
) -> dict[str, object]:
    return cli_json(
        db, expected, "--actor", ACTOR, "order", "place", "--id", "ORD-1",
        "--hospital", hospital_id, "--urgency", urgency, "--placed-at", "2026-12-24T09:00",
        "--required-by", "2026-12-24T21:00", "--placed-by", placed_by, "--line", line,
    )


def place(db: Path, quantity: int = 1) -> dict[str, object]:
    add_hospital(db, "North General")
    line = f"red_cells:A+:PAT-77:{quantity}"
    return place_attempt(
        db, 0, hospital_id="H-1", line=line, placed_by="lab-north", urgency="urgent"
    )


def allocate(db: Path, expected: int = 0) -> dict[str, object]:
    return cli_json(db, expected, "--actor", ACTOR, "order", "allocate", "ORD-1", "--at", AT)


def first_allocation_id(allocated: dict[str, object]) -> str:
    return str(allocated["allocations"][0]["allocation_id"])  # type: ignore[index]


def crossmatch(db: Path, allocation_id: str) -> dict[str, object]:
    return cli_json(
        db, 0, "--actor", ACTOR, "order", "crossmatch", allocation_id,
        "--result", "compatible", "--performed-at", AT, "--performed-by", "tech-1",
    )


def issue(db: Path) -> dict[str, object]:
    return cli_json(
        db, 0, "--actor", ACTOR, "dispatch", "issue", "ORD-1", "--id", "ISS-1", "--at", AT
    )


def test_order_to_delivery_flow(db: Path) -> None:
    seed_stock(db)
    placed = place(db)
    assert placed["order"]["status"] == "placed"  # type: ignore[index]
    allocated = allocate(db)
    assert allocated["complete"] is True
    crossed = crossmatch(db, first_allocation_id(allocated))
    assert crossed["crossmatch"]["result"] == "compatible"  # type: ignore[index]
    assert issue(db)["units"] == ["U-1"]
    packed = cli_json(
        db, 0, "--actor", ACTOR, "dispatch", "shipment-pack", "ISS-1",
        "--box", "BOX-1", "--id", "SHP-1", "--at", AT,
    )
    assert packed["shipment"]["status"] == "packed"  # type: ignore[index]
    cli_text(
        db, 0, "--actor", ACTOR, "dispatch", "shipment-dispatch", "SHP-1",
        "--handed-to", "courier-7", "--at", AT,
    )
    cli_text(
        db, 0, "--actor", ACTOR, "dispatch", "shipment-temperature", "SHP-1",
        "--celsius", "4.5", "--at", AT,
    )
    delivered = cli_json(
        db, 0, "--actor", ACTOR, "dispatch", "shipment-deliver", "SHP-1",
        "--received-by", "lab-north", "--at", "2026-12-24T13:00",
    )
    assert delivered["excursion"] is False
    shown = cli_json(db, 0, "order", "show", "ORD-1")
    assert shown["order"]["status"] == "completed"  # type: ignore[index]


def test_allocation_shortage_exits_one_with_payload(db: Path) -> None:
    seed_stock(db)
    place(db, quantity=3)
    allocated = allocate(db, expected=1)
    assert allocated["complete"] is False
    assert allocated["shortages"][0]["shortfall"] == 2  # type: ignore[index]


def test_bad_line_spec_exit_two_unknown_hospital_exit_one(db: Path) -> None:
    payload = place_attempt(db, 2, hospital_id="H-9", line="red_cells:A+")
    assert payload["error"] == "bad_order_line"
    payload = place_attempt(db, 1, hospital_id="H-9", line="red_cells:A+:PAT-1:1")
    assert payload["error"] == "hospital_not_found"


def test_return_flow_through_cli(db: Path) -> None:
    seed_stock(db)
    place(db)
    crossmatch(db, first_allocation_id(allocate(db)))
    issue(db)
    refused_return = cli_json(
        db, 1, "--actor", ACTOR, "dispatch", "return-record", "U-1",
        "--at", "2026-12-24T17:00", "--id", "RET-1",
    )
    assert refused_return["return"]["reason_code"] == "seal_broken"  # type: ignore[index]
    discarded = cli_json(
        db, 0, "--actor", ACTOR, "dispatch", "return-discard", "RET-1",
        "--reason", "quality_failure", "--at", "2026-12-24T18:00",
    )
    assert discarded["return"]["status"] == "discarded"  # type: ignore[index]


def test_hospital_suspend_blocks_orders(db: Path) -> None:
    add_hospital(db, "North")
    cli_text(db, 0, "--actor", ACTOR, "hospital", "status", "H-1", "suspended")
    payload = place_attempt(db, 1, hospital_id="H-1", line="red_cells:A+:PAT-1:1")
    assert payload["error"] == "hospital_suspended"
    listing = cli_json(db, 0, "hospital", "list", "--status", "suspended")
    assert listing["count"] == 1
