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


def test_line_spec_flags_recorded_and_bad_tokens_refused(db: Path) -> None:
    add_hospital(db, "North General")
    line = ("red_cells:A+:PAT-77:1:antigen=K:antigen=c:irradiated:washed"
            ":screen-negative:group-confirmed")
    placed = place_attempt(db, 0, hospital_id="H-1", line=line, urgency="urgent")
    recorded = placed["lines"][0]  # type: ignore[index]
    assert recorded["required_antigens"] == ["K", "c"]
    assert recorded["irradiated_required"] is True
    assert recorded["washed_required"] is True
    assert recorded["antibody_screen_negative"] is True
    assert recorded["patient_group_confirmed"] is True
    bad_quantity = place_attempt(db, 2, hospital_id="H-1", line="red_cells:A+:PAT-1:two")
    assert bad_quantity["error"] == "bad_order_line"
    bad_token = place_attempt(db, 2, hospital_id="H-1", line="red_cells:A+:PAT-1:1:frozen")
    assert bad_token["error"] == "bad_order_line"


def test_order_list_release_expire_and_cancel(db: Path) -> None:
    seed_stock(db)
    place(db)
    allocation_id = first_allocation_id(allocate(db))
    listing = cli_json(db, 0, "order", "list", "--hospital", "H-1", "--status", "allocated",
                       "--urgency", "urgent")
    assert [order["order_id"] for order in listing["orders"]] == ["ORD-1"]  # type: ignore[union-attr]
    assert cli_text(db, 0, "order", "list") == "ORD-1\tH-1\tallocated\turgent\n"
    assert cli_text(db, 0, "order", "list", "--status", "cancelled") == "no orders found\n"
    allocations = cli_json(db, 0, "order", "allocations", "--order", "ORD-1",
                           "--status", "reserved")
    assert [item["allocation_id"] for item in allocations["allocations"]] == [allocation_id]  # type: ignore[union-attr]
    released = cli_json(db, 0, "--actor", ACTOR, "order", "release", allocation_id,
                        "--reason", "sample redrawn", "--at", AT)
    assert released["allocation"]["status"] == "released"  # type: ignore[index]
    assert released["allocation"]["release_reason"] == "sample redrawn"  # type: ignore[index]
    allocate(db)
    expired = cli_json(db, 1, "--actor", ACTOR, "order", "expire-reservations",
                       "--at", "2026-12-25T11:00")
    assert expired["count"] == 1
    assert expired["expired"][0]["status"] == "expired"  # type: ignore[index]
    assert cli_text(db, 0, "--actor", ACTOR, "order", "expire-reservations",
                    "--at", "2026-12-25T12:00") == "no reservations lapsed\n"
    cancelled = cli_json(db, 0, "--actor", ACTOR, "order", "cancel", "ORD-1",
                         "--reason", "surgery postponed", "--at", "2026-12-25T13:00")
    assert cancelled["order"]["status"] == "cancelled"  # type: ignore[index]


def test_electronic_issue_and_antigen_commands(db: Path) -> None:
    seed_stock(db)
    add_hospital(db, "North General")
    line = "red_cells:A+:PAT-77:1:screen-negative:group-confirmed"
    place_attempt(db, 0, hospital_id="H-1", line=line, urgency="urgent")
    allocation_id = first_allocation_id(allocate(db))
    text = cli_text(db, 0, "--actor", ACTOR, "order", "electronic-issue", allocation_id,
                    "--at", AT)
    assert text == f"XM-{allocation_id}-1\tU-1\telectronic issue approved\n"
    bad = cli_json(db, 2, "--actor", ACTOR, "order", "antigen", "U-1", "--antigen", "K",
                   "--result", "weak", "--tested-at", AT, "--tested-by", "tech-1")
    assert bad["error"] == "bad_antigen_result"
    typed = cli_json(db, 0, "--actor", ACTOR, "order", "antigen", "U-1", "--antigen", "K",
                     "--result", "negative", "--tested-at", AT, "--tested-by", "tech-1")
    assert typed["antigen_result"]["antigen"] == "K"  # type: ignore[index]
    assert typed["antigen_result"]["negative"] is True  # type: ignore[index]
    cli_text(db, 0, "--actor", ACTOR, "order", "antigen", "U-1", "--antigen", "c",
             "--result", "positive", "--tested-at", AT, "--tested-by", "tech-1")
    listed = cli_json(db, 0, "order", "antigens", "U-1")
    assert listed["unit_id"] == "U-1"
    assert [(item["antigen"], item["negative"]) for item in listed["antigen_results"]] == [  # type: ignore[union-attr]
        ("K", True), ("c", False)]
    assert cli_text(db, 0, "order", "antigens", "U-1") == "K\tnegative\nc\tpositive\n"


def packed_via_cli(db: Path) -> None:
    seed_stock(db)
    place(db)
    crossmatch(db, first_allocation_id(allocate(db)))
    issue(db)
    cli_text(db, 0, "--actor", ACTOR, "dispatch", "shipment-pack", "ISS-1",
             "--box", "BOX-1", "--id", "SHP-1", "--at", AT)


def test_dispatch_issues_handover_shipments_and_cancel(db: Path) -> None:
    packed_via_cli(db)
    issues = cli_json(db, 0, "dispatch", "issues", "--order", "ORD-1", "--hospital", "H-1")
    assert [note["issue_id"] for note in issues["issues"]] == ["ISS-1"]  # type: ignore[union-attr]
    assert cli_text(db, 0, "dispatch", "issues") == f"ISS-1\tORD-1\tH-1\t{ACTOR}\n"
    cli_text(db, 0, "--actor", ACTOR, "dispatch", "shipment-dispatch", "SHP-1",
             "--handed-to", "courier-7", "--at", AT)
    handed = cli_json(db, 0, "--actor", ACTOR, "dispatch", "shipment-handover", "SHP-1",
                      "--handed-to", "hospital-porter", "--at", "2026-12-24T12:00")
    assert handed["shipment"]["status"] == "in_transit"  # type: ignore[index]
    shipments = cli_json(db, 0, "dispatch", "shipments", "--hospital", "H-1",
                         "--status", "in_transit")
    assert [item["shipment_id"] for item in shipments["shipments"]] == ["SHP-1"]  # type: ignore[union-attr]
    assert cli_text(db, 0, "dispatch", "shipments", "--status", "delivered") == (
        "no shipments found\n")


def test_dispatch_shipment_cancel_and_excursion_delivery(db: Path) -> None:
    packed_via_cli(db)
    cancelled = cli_json(db, 0, "--actor", ACTOR, "dispatch", "shipment-cancel", "SHP-1",
                         "--reason", "courier unavailable", "--at", AT)
    assert cancelled["shipment"]["status"] == "cancelled"  # type: ignore[index]
    cli_text(db, 0, "--actor", ACTOR, "dispatch", "shipment-pack", "ISS-1",
             "--box", "BOX-1", "--id", "SHP-2", "--at", AT)
    cli_text(db, 0, "--actor", ACTOR, "dispatch", "shipment-dispatch", "SHP-2",
             "--handed-to", "courier-7", "--at", AT)
    cli_text(db, 0, "--actor", ACTOR, "dispatch", "shipment-temperature", "SHP-2",
             "--celsius", "9.0", "--at", AT)
    text = cli_text(db, 1, "--actor", ACTOR, "dispatch", "shipment-deliver", "SHP-2",
                    "--received-by", "lab-north", "--at", "2026-12-24T13:00")
    assert text == "SHP-2\tdelivered\tH-1\tbox BOX-1\tEXCURSION: 1 units quarantined\n"
