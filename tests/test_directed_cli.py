"""Directed CLI: request/record/standing exits, payloads, role verbs."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

AT = "2027-01-01T09:00"


def open_request(db: Path, expect: int = 0) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "directed", "request", "DR-1",
                    "--ref", "PAT-9", "--patient-group", "A+",
                    "--component-type", "red_cells", "--units", "2",
                    "--needed-by", "2027-01-15", "--at", AT)


def record(db: Path, expect: int, donation_id: str, *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "directed", "record", donation_id,
                    "--request", "DR-1", "--donor", "D-1", "--donor-group", "O-",
                    "--relationship", "sibling", "--donated-on", "2027-01-10",
                    "--at", AT, *extra)


def test_request_record_standing_flow(db_with_donor: Path) -> None:
    payload = open_request(db_with_donor)
    request = payload["request"]
    assert isinstance(request, dict) and request["status"] == "open"
    first = record(db_with_donor, 0, "DD-1")
    assessment = first["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["accepted"] is True
    assert assessment["irradiation_required"] is True
    cli_json(db_with_donor, 1, "directed", "standing", "DR-1")
    record(db_with_donor, 0, "DD-2", "--irradiated")
    standing = cli_json(db_with_donor, 0, "directed", "standing", "DR-1")
    assert standing["usable"] == 2
    text = cli_text(db_with_donor, 0, "directed", "list", "--status", "open")
    assert "DR-1\tPAT-9" in text


def test_excluded_donation_exits_one(db_with_donor: Path) -> None:
    open_request(db_with_donor)
    payload = record(db_with_donor, 1, "DD-1", "--confidential-exclusion")
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["accepted"] is False
    assert assessment["reason_codes"] == ["confidential_unit_exclusion"]


def test_role_verbs_and_blank_actor(db: Path) -> None:
    assert is_mutation(["request"], "directed")
    assert is_mutation(["record"], "directed")
    assert not is_mutation(["standing"], "directed")
    assert not is_mutation(["list"], "directed")
    assert_blank_actor(db, "directed", "request", "DR-1", "--ref", "PAT-9",
                       "--patient-group", "A+", "--component-type", "red_cells",
                       "--units", "2", "--needed-by", "2027-01-15", "--at", AT)
