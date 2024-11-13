"""Recipient, transfusion, and trace CLI outcomes and exit codes."""

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from order_helpers import issued_order
from veinline.store import Store

ADD = ("recipient", "add", "--ref", "PAT-77", "--blood-group", "A+",
       "--antibody", "K", "--at", "2026-12-24T08:00")
RECORD = ("transfusion", "record", "--unit", "U-1", "--recipient", "PAT-77",
          "--transfused-at", "2026-12-24T13:00", "--volume-ml", "250")


def seed_issued(db: Path) -> None:
    with Store(db) as store:
        issued_order(store)


def test_recipient_add_list_show(db: Path) -> None:
    assert cli_json(db, 2, *ADD)["error"] == "blank_actor"
    payload = cli_json(db, 0, "--actor", ACTOR, *ADD)
    recipient = payload["recipient"]
    assert isinstance(recipient, dict)
    assert recipient["antibody_history"] is True
    assert recipient["known_antibodies"] == ["K"]
    assert recipient["registered_by"] == ACTOR
    listing = cli_json(db, 0, "recipient", "list", "--antibody-history")
    assert listing["count"] == 1
    assert cli_json(db, 0, "recipient", "list", "--no-antibody-history")["count"] == 0
    shown = cli_json(db, 0, "recipient", "show", "PAT-77")
    assert shown["count"] == 0 and shown["transfusions"] == []
    assert "PAT-77\tA+\tantibodies K" in cli_text(db, 0, "recipient", "show", "PAT-77")
    assert cli_json(db, 1, "recipient", "show", "PAT-404")["error"] == "recipient_not_found"
    bad = ("recipient", "add", "--ref", "PAT-1", "--blood-group", "Z+")
    assert cli_json(db, 2, "--actor", ACTOR, *bad)["error"] == "unknown_blood_group"


def test_transfusion_record_list_and_negative_outcome(db: Path) -> None:
    seed_issued(db)
    cli_json(db, 0, "--actor", ACTOR, *ADD)
    assert cli_json(db, 2, *RECORD)["error"] == "blank_actor"
    payload = cli_json(db, 0, "--actor", ACTOR, *RECORD)
    record = payload["transfusion"]
    assert isinstance(record, dict)
    assert (record["hospital_id"], record["order_id"], record["issue_id"]) == \
        ("H-1", "ORD-1", "ISS-1")
    assert cli_json(db, 1, "--actor", ACTOR, *RECORD)["error"] == "unit_already_transfused"
    adverse = ("transfusion", "record", "--unit", "U-2", "--recipient", "PAT-77",
               "--transfused-at", "2026-12-24T13:30", "--volume-ml", "60",
               "--outcome", "adverse_suspected", "--notes", "febrile reaction")
    payload = cli_json(db, 1, "--actor", ACTOR, *adverse)
    adverse_record = payload["transfusion"]
    assert isinstance(adverse_record, dict)
    assert adverse_record["outcome"] == "adverse_suspected"
    listing = cli_json(db, 0, "transfusion", "list", "--outcome", "completed")
    assert listing["count"] == 1
    assert cli_json(db, 0, "transfusion", "list", "--recipient", "PAT-77")["count"] == 2
    bad = ("transfusion", "list", "--outcome", "fine")
    assert cli_json(db, 2, *bad)["error"] == "unknown_transfusion_outcome"
    shown = cli_json(db, 0, "recipient", "show", "PAT-77")
    assert shown["count"] == 2


def test_trace_unit_and_donor(db: Path) -> None:
    seed_issued(db)
    cli_json(db, 0, "--actor", ACTOR, *ADD)
    cli_json(db, 0, "--actor", ACTOR, *RECORD)
    trace = cli_json(db, 0, "trace", "unit", "U-1")["trace"]
    assert isinstance(trace, dict)
    assert (trace["donor_id"], trace["donation_id"], trace["recipient_ref"]) == \
        ("D-1", "DON-U-1", "PAT-77")
    assert trace["donation_components"] == ["U-1"]
    text = cli_text(db, 0, "trace", "unit", "U-2")
    assert "recipient -" in text and "issue ISS-1" in text
    donor = cli_json(db, 0, "trace", "donor", "D-1")["trace"]
    assert isinstance(donor, dict)
    assert [(entry["unit_id"], entry["recipient_ref"]) for entry in donor["entries"]] == \
        [("U-1", "PAT-77"), ("U-2", None)]
    assert "U-1" in cli_text(db, 0, "trace", "donor", "D-1")
    assert cli_json(db, 1, "trace", "unit", "U-404")["error"] == "unit_not_found"
    assert cli_json(db, 1, "trace", "donor", "D-404")["error"] == "donor_not_found"
