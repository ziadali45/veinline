"""Stem cell CLI: banking, listing, search, reserve/release/discard."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from veinline.roles import is_mutation

ADD = ("stemcell", "unit-add", "--collection-site", "City Maternity",
       "--collected-at", "2026-12-20T08:00", "--volume-ml", "95",
       "--hla-a", "02:01,03:01", "--hla-b", "07:02,44:02",
       "--hla-dr", "04:01,15:01", "--blood-group", "O+")


def _add(db: Path, unit_id: str, tnc: str = "1200000000", cd34: str = "6000000",
         *extra: str) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, *ADD, "--id", unit_id, "--tnc", tnc,
                    "--cd34", cd34, "--cryo-tank", "TANK-1",
                    "--cryo-position", f"POS-{unit_id}", *extra)


def test_unit_add_and_units(db: Path) -> None:
    payload = _add(db, "CB-1")
    unit = payload["unit"]
    assert isinstance(unit, dict)
    assert unit["unit_id"] == "CB-1" and unit["searchable"] is True
    assert unit["hla"] == {"a": ["A*02:01", "A*03:01"], "b": ["B*07:02", "B*44:02"],
                           "dr": ["DRB1*04:01", "DRB1*15:01"]}
    assert unit["total_nucleated_cells"] == 1_200_000_000
    text = cli_text(db, 0, "stemcell", "units")
    assert "CB-1\tO+\tavailable/cryopreserved" in text and "TANK-1/POS-CB-1" in text
    listed = cli_json(db, 0, "stemcell", "units", "--blood-group", "O+")
    assert listed["count"] == 1
    assert cli_json(db, 0, "stemcell", "units", "--blood-group", "A-")["count"] == 0
    assert "no cord units" in cli_text(db, 0, "stemcell", "units", "--status", "reserved")


def test_unit_add_refusals_exit_2(db: Path) -> None:
    _add(db, "CB-1")
    duplicate = cli_json(db, 1, "--actor", ACTOR, *ADD, "--id", "CB-1",
                         "--tnc", "1200000000", "--cd34", "6000000",
                         "--cryo-tank", "TANK-1", "--cryo-position", "POS-OTHER")
    assert duplicate["error"] == "duplicate_cord_unit"
    bad_allele = cli_json(db, 2, "--actor", ACTOR, *ADD, "--id", "CB-2",
                          "--tnc", "1200000000", "--cd34", "6000000",
                          "--cryo-tank", "TANK-1", "--cryo-position", "POS-CB-2",
                          "--hla-a", "99:99,03:01")
    # argparse keeps the last repeated flag, so this is the bad typing.
    assert bad_allele["error"] == "unknown_hla_allele"
    no_actor = cli_json(db, 2, *ADD, "--id", "CB-2", "--tnc", "1200000000",
                        "--cd34", "6000000", "--cryo-tank", "TANK-1",
                        "--cryo-position", "POS-CB-2")
    assert no_actor["error"] == "blank_actor"
    bad_group = cli_json(db, 2, "stemcell", "units", "--blood-group", "X+")
    assert bad_group["error"] == "unknown_blood_group"


def test_read_verbs() -> None:
    assert not is_mutation(["units"], "stemcell")
    assert not is_mutation(["search"], "stemcell")
    for verb in ("unit-add", "reserve", "release", "discard"):
        assert is_mutation([verb], "stemcell"), verb

SEARCH = ("stemcell", "search", "--hla-a", "02:01,03:01", "--hla-b", "07:02,44:02",
          "--hla-dr", "04:01,15:01", "--weight-kg", "20")


def test_search_adequate_and_no_adequate_payload(db: Path) -> None:
    _add(db, "CB-LOW", tnc="100000000")
    payload = cli_json(db, 1, *SEARCH)
    assert payload["adequate_count"] == 0 and payload["considered"] == 1
    matches = payload["matches"]
    assert isinstance(matches, list) and len(matches) == 1
    assert matches[0]["grade"]["label"] == "6/6"
    assert matches[0]["adequate"] is False
    assert matches[0]["refusal_codes"] == ["tnc_dose_below_minimum"]
    assert matches[0]["dose"]["tnc_per_kg"]["fraction"] == "5000000"
    text = cli_text(db, 1, *SEARCH)
    assert text.startswith("no adequate cord unit at 4/6")
    _add(db, "CB-6")
    found = cli_json(db, 0, *SEARCH)
    assert found["adequate_count"] == 1
    assert [m["unit"]["unit_id"] for m in found["matches"]] == ["CB-6", "CB-LOW"]
    assert "CB-6\t6/6" in cli_text(db, 0, *SEARCH)
    refused_floor = cli_json(db, 2, *SEARCH, "--min-match", "3")
    assert refused_floor["error"] == "invalid_min_match"


def test_reserve_release_discard_commands(db: Path) -> None:
    _add(db, "CB-1")
    _add(db, "CB-LOW", tnc="100000000")
    inadequate = cli_json(db, 1, "--actor", ACTOR, "stemcell", "reserve", "CB-LOW",
                          "--recipient", "R-1", "--hla-a", "02:01,03:01",
                          "--hla-b", "07:02,44:02", "--hla-dr", "04:01,15:01",
                          "--weight-kg", "20")
    assert inadequate["error"] == "unit_not_adequate"
    held = cli_json(db, 0, "--actor", ACTOR, "stemcell", "reserve", "CB-1",
                    "--recipient", "R-1", "--hla-a", "02:01,03:01",
                    "--hla-b", "07:02,44:02", "--hla-dr", "04:01,15:01",
                    "--weight-kg", "20", "--at", "2026-12-24T10:00")
    assert held["match"]["unit"]["status"] == "reserved"
    assert held["match"]["unit"]["reserved_for"] == "R-1"
    assert held["match"]["grade"]["by_locus"] == {"A": 2, "B": 2, "DR": 2}
    blocked = cli_json(db, 1, "--actor", ACTOR, "stemcell", "discard", "CB-1",
                       "--reason", "contamination")
    assert blocked["error"] == "cord_unit_reserved"
    released = cli_json(db, 0, "--actor", ACTOR, "stemcell", "release", "CB-1",
                        "--notes", "transplant postponed")
    assert released["unit"]["status"] == "available"
    discarded = cli_json(db, 0, "--actor", ACTOR, "stemcell", "discard", "CB-LOW",
                         "--reason", "low_cell_count")
    assert discarded["unit"]["status"] == "discarded"
    assert discarded["unit"]["discard_reason"] == "low_cell_count"
    bad_reason = cli_json(db, 2, "--actor", ACTOR, "stemcell", "discard", "CB-1",
                          "--reason", "dropped_it")
    assert bad_reason["error"] == "unknown_discard_reason"
    again = cli_json(db, 1, "--actor", ACTOR, "stemcell", "release", "CB-1")
    assert again["error"] == "cord_unit_not_reserved"
