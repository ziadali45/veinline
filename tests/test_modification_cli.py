"""Modification CLI: lifecycle exits, payloads, role verbs."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from conftest import ACTOR, NOW, assert_blank_actor, cli_json, cli_text, seed_donation, seed_unit
from veinline.roles import is_mutation
from veinline.store import Store
from veinline.timeutil import format_datetime

AT = format_datetime(NOW)


def seeded_db(db: Path) -> Path:
    with Store(db) as store:
        seed_donation(store, collected_at=NOW - timedelta(days=4))
        seed_unit(store, "U-1", "DON-1", status="available",
                  collected_at=NOW - timedelta(days=4),
                  expires_at=NOW + timedelta(days=20))
        seed_unit(store, "U-2", "DON-1", status="available",
                  collected_at=NOW - timedelta(days=4),
                  expires_at=NOW + timedelta(days=20))
    return db


def request(db: Path, expect: int, order_id: str, *extra: str,
            actor: str = ACTOR) -> dict[str, object]:
    return cli_json(db, expect, "--actor", actor, "modification", "request",
                    order_id, "--at", AT, *extra)


def test_aliquot_flow_end_to_end(db: Path) -> None:
    seeded_db(db)
    payload = request(db, 0, "MO-1", "--unit", "U-1", "--type", "aliquoting",
                      "--aliquots", "50,50,50,50,60", "--open-system")
    order = payload["order"]
    assert isinstance(order, dict) and order["status"] == "requested"
    refused = cli_json(db, 1, "--actor", ACTOR, "modification", "approve",
                       "MO-1", "--at", AT)
    assert refused["error"] == "modification_self_approval"
    cli_json(db, 0, "--actor", "tech-1", "modification", "approve", "MO-1",
             "--at", AT)
    cli_json(db, 0, "--actor", "tech-1", "modification", "start", "MO-1",
             "--at", AT)
    text_done = cli_text(db, 0, "--actor", "tech-1", "modification",
                         "complete", "MO-1", "--at", AT)
    assert "aliquots MO-1-A1,MO-1-A2" in text_done
    assert "residual 20ml" in text_done
    done = cli_json(db, 0, "modification", "show", "MO-1", "--at", AT)
    completed = done["order"]
    assert isinstance(completed, dict)
    assert completed["residual_ml"] == 20
    assert completed["modified_expires_at"] == format_datetime(
        NOW + timedelta(hours=24))
    aliquots = done["aliquots"]
    assert isinstance(aliquots, list) and len(aliquots) == 5
    shown = cli_json(db, 0, "modification", "show", "MO-1", "--at", AT)
    standing = shown["standing"]
    assert isinstance(standing, dict)
    assert standing["reason_codes"] == ["order_closed"]
    summary = cli_json(db, 0, "modification", "summary", "--at", AT)
    assert summary["aliquots"] == 5 and summary["residual_ml"] == 20
    text = cli_text(db, 0, "modification", "list", "--status", "completed")
    assert "MO-1\taliquoting\tunit U-1" in text


def test_irradiation_reject_cancel_and_overdue_exits(db: Path) -> None:
    seeded_db(db)
    request(db, 0, "MO-1", "--unit", "U-1", "--type", "irradiation",
            "--dose-gy", "25")
    later = format_datetime(NOW + timedelta(days=21))
    cli_json(db, 1, "modification", "show", "MO-1", "--at", later)
    summary = cli_json(db, 1, "modification", "summary", "--at", later)
    assert summary["overdue_open"] == 1
    rejected = cli_json(db, 0, "--actor", "tech-1", "modification", "reject",
                        "MO-1", "--reason", "not indicated", "--at", AT)
    order = rejected["order"]
    assert isinstance(order, dict) and order["status"] == "rejected"
    request(db, 0, "MO-2", "--unit", "U-2", "--type", "washing",
            "--wash-cycles", "2")
    cli_json(db, 0, "--actor", ACTOR, "modification", "cancel", "MO-2",
             "--reason", "discharged", "--at", AT)
    text = cli_text(db, 0, "modification", "list", "--type", "washing")
    assert "MO-2\twashing" in text
    empty = cli_text(db, 0, "modification", "list", "--status", "approved")
    assert empty.strip() == "no modification orders"


def test_bad_input_exits_two(db: Path) -> None:
    seeded_db(db)
    handoff = request(db, 2, "MO-1", "--unit", "U-1",
                      "--type", "pathogen_reduction")
    assert handoff["error"] == "modification_pathogen_reduction_handoff"
    dose = request(db, 2, "MO-1", "--unit", "U-1", "--type", "irradiation",
                   "--dose-gy", "24")
    assert dose["error"] == "modification_dose_out_of_range"
    bad = request(db, 2, "MO-1", "--unit", "U-1", "--type", "aliquoting",
                  "--aliquots", "50,fifty")
    assert bad["error"] == "bad_aliquot_volume"
    missing = cli_json(db, 1, "modification", "show", "MO-9", "--at", AT)
    assert missing["error"] == "modification_order_not_found"


def test_role_verbs_and_blank_actor(db: Path) -> None:
    for verb in ("request", "approve", "reject", "cancel", "start", "complete"):
        assert is_mutation([verb], "modification"), verb
    for verb in ("show", "list", "summary"):
        assert not is_mutation([verb], "modification"), verb
    assert_blank_actor(db, "modification", "request", "MO-1", "--unit", "U-1",
                       "--type", "irradiation", "--dose-gy", "25", "--at", AT)
