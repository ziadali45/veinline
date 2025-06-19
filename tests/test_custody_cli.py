"""Custody CLI: exit 0, exit 1 rejected-or-gap payload, exit 2 input."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, run_cli


def register(db: Path, sample_id: str = "SMP-1", volume: str = "4.5") -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, "custody", "register", "--id", sample_id,
                    "--type", "edta_whole_blood", "--source-ref", "DON-1",
                    "--collected-at", "2026-12-24T08:00", "--collected-by", "ward-1",
                    "--container", "edta_tube", "--volume-ml", volume)


def test_register_transfer_receive_accept_timeline(db: Path) -> None:
    payload = register(db)
    sample = payload["sample"]
    assert isinstance(sample, dict) and sample["volume_ml"] == "4.5"
    assert sample["status"] == "registered"
    cli_json(db, 0, "--actor", ACTOR, "custody", "transfer", "SMP-1", "--id", "TR-1",
             "--from", "ward-1", "--to", "lab-1", "--dispatched-at", "2026-12-24T09:00")
    cli_json(db, 0, "--actor", ACTOR, "custody", "receive", "TR-1",
             "--at", "2026-12-24T10:00", "--temperature-celsius", "5.5")
    accepted = cli_json(db, 0, "--actor", ACTOR, "custody", "accept", "SMP-1",
                        "--at", "2026-12-24T11:00")
    assert accepted["accepted"] is True and accepted["reason_codes"] == []
    transit = accepted["transit_minutes"]
    assert isinstance(transit, dict) and transit["fraction"] == "180"
    timeline = cli_json(db, 0, "custody", "timeline", "SMP-1", "--at", "2026-12-24T12:00")
    assert timeline["holder"] == "lab-1" and timeline["gaps"] == []
    aliquot = cli_json(db, 0, "--actor", ACTOR, "custody", "aliquot", "SMP-1",
                       "--id", "SMP-1A", "--volume-ml", "1.5", "--at", "2026-12-24T12:00")
    child = aliquot["sample"]
    assert isinstance(child, dict) and child["parent_sample_id"] == "SMP-1"
    text = cli_text(db, 0, "custody", "timeline", "SMP-1")
    assert "holder\tlab-1" in text and "aliquot of SMP-1" in text


def test_rejection_exits_1_with_payload(db: Path) -> None:
    register(db, volume="2")
    payload = cli_json(db, 1, "--actor", ACTOR, "custody", "accept", "SMP-1",
                       "--at", "2026-12-24T09:00", "--clotted",
                       "--temperature-celsius", "12")
    assert payload["accepted"] is False
    assert payload["reason_codes"] == [
        "clotted", "insufficient_volume", "temperature_out_of_range"]
    shortfall = payload["volume_shortfall_ml"]
    assert isinstance(shortfall, dict) and shortfall["fraction"] == "1"
    rejected = cli_json(db, 1, "custody", "rejected")
    assert rejected["count"] == 1
    cli_json(db, 1, "custody", "timeline", "SMP-1")
    due = cli_json(db, 0, "custody", "retention-due", "--at", "2026-12-25T09:00")
    assert due["count"] == 1
    disposed = cli_json(db, 0, "--actor", ACTOR, "custody", "dispose", "SMP-1",
                        "--method", "incineration", "--at", "2026-12-25T09:00")
    sample = disposed["sample"]
    assert isinstance(sample, dict) and sample["status"] == "disposed"
    assert cli_json(db, 0, "custody", "rejected")["count"] == 0


def test_gap_timeline_exits_1(db: Path) -> None:
    register(db)
    cli_json(db, 0, "--actor", ACTOR, "custody", "transfer", "SMP-1", "--id", "TR-1",
             "--from", "porter-9", "--to", "lab-1",
             "--dispatched-at", "2026-12-24T10:15")
    cli_json(db, 0, "--actor", ACTOR, "custody", "receive", "TR-1",
             "--at", "2026-12-24T11:00", "--clotted")
    timeline = cli_json(db, 1, "custody", "timeline", "SMP-1")
    gaps = timeline["gaps"]
    assert isinstance(gaps, list) and len(gaps) == 1
    gap = gaps[0]
    assert isinstance(gap, dict) and gap["reason"] == "unaccounted_holder"
    minutes = gap["minutes"]
    assert isinstance(minutes, dict) and minutes["fraction"] == "135"
    text = cli_text(db, 1, "custody", "timeline", "SMP-1")
    assert "gap\tunaccounted_holder" in text and "\tclotted" in text


def test_unusable_input_exits_2(db: Path) -> None:
    code, text = run_cli(db, "--json", "--actor", ACTOR, "custody", "register",
                         "--id", "SMP-1", "--type", "plasma-ish", "--source-ref", "DON-1",
                         "--collected-at", "2026-12-24T08:00", "--collected-by", "ward-1",
                         "--container", "edta_tube", "--volume-ml", "4.5")
    assert code == 2 and "unknown_sample_type" in text
    register(db)
    code, text = run_cli(db, "--json", "--actor", ACTOR, "custody", "accept", "SMP-404")
    assert code == 1 and "sample_not_found" in text
    code, text = run_cli(db, "--json", "custody", "register", "--id", "SMP-2",
                         "--type", "serum", "--source-ref", "DON-1",
                         "--collected-at", "2026-12-24T08:00", "--collected-by", "ward-1",
                         "--container", "serum_tube", "--volume-ml", "lots")
    assert code == 2 and "invalid_volume_ml" in text
