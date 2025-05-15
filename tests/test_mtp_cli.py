"""MTP CLI: exit 0/1 criteria-met-or-noncompliant payload/2 unusable."""

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from veinline.roles import is_mutation

CRITICAL = ("--patient", "PAT-1", "--mechanism", "penetrating", "--sbp", "80",
            "--hr", "130", "--fast-positive")
CALM = ("--patient", "PAT-2", "--mechanism", "blunt", "--sbp", "120", "--hr", "70")


def test_assess_exit_codes_and_exact_payload(db: Path) -> None:
    payload = cli_json(db, 1, "mtp", "assess", *CRITICAL)
    assert payload["abc_score"] == 4 and payload["criteria_met"] is True
    shock = payload["shock_index"]
    assert isinstance(shock, dict) and shock["fraction"] == "13/8"
    calm = cli_json(db, 0, "mtp", "assess", *CALM)
    assert calm["abc_score"] == 0 and calm["criteria_met"] is False
    text = cli_text(db, 1, "mtp", "assess", *CRITICAL)
    assert "ABC 4/4" in text and "criteria met" in text


def test_assess_lab_miss_exits_one_even_when_calm(db: Path) -> None:
    payload = cli_json(db, 1, "mtp", "assess", *CALM, "--hb", "65", "--platelets", "40",
                       "--fibrinogen", "1.2", "--inr", "1.8", "--ionised-calcium", "0.9")
    labs = payload["labs"]
    assert isinstance(labs, dict) and labs["compliant"] is False
    findings = labs["findings"]
    assert isinstance(findings, list) and len(findings) == 5
    partial = cli_json(db, 2, "mtp", "assess", *CALM, "--hb", "65")
    assert partial["error"] == "incomplete_lab_panel"
    bad = cli_json(db, 2, "mtp", "assess", "--patient", "PAT-1", "--mechanism", "blunt",
                   "--sbp", "9", "--hr", "80")
    assert bad["error"] == "systolic_bp_out_of_range"


def test_activate_and_override(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, "mtp", "activate", "--id", "MTP-1",
                       *CRITICAL, "--at", "2026-12-24T09:30")
    activation = payload["activation"]
    assert isinstance(activation, dict) and activation["status"] == "active"
    first = payload["first_pack"]
    assert isinstance(first, dict)
    assert (first["red_cells"], first["plasma"], first["platelet_doses"]) == (6, 6, 1)
    refused = cli_json(db, 1, "--actor", ACTOR, "mtp", "activate", "--id", "MTP-2", *CALM)
    assert refused["error"] == "activation_criteria_not_met"
    override = cli_json(db, 0, "--actor", ACTOR, "mtp", "activate", "--id", "MTP-2", *CALM,
                        "--override-reason", "expanding haematoma")
    body = override["activation"]
    assert isinstance(body, dict) and body["override_reason"] == "expanding haematoma"
    no_actor = cli_json(db, 2, "mtp", "activate", "--id", "MTP-3", *CRITICAL)
    assert no_actor["error"] == "blank_actor"


def test_read_verbs_registered() -> None:
    assert not is_mutation(["assess"], "mtp")
    assert not is_mutation(["summary"], "mtp")
    for verb in ("activate", "pack", "deactivate"):
        assert is_mutation([verb], "mtp"), verb
    assert is_mutation(["assess"], "competency")  # area-scoped, not global


def activated(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "mtp", "activate", "--id", "MTP-1", *CRITICAL,
             "--at", "2026-12-24T09:30")


def test_pack_summary_and_deactivate_flow(db: Path) -> None:
    activated(db)
    empty = cli_json(db, 1, "mtp", "summary", "MTP-1")  # no ratio yet: noncompliant
    totals = empty["totals"]
    assert isinstance(totals, dict) and totals["plasma_ratio"] is None
    payload = cli_json(db, 0, "--actor", ACTOR, "mtp", "pack", "MTP-1",
                       "--at", "2026-12-24T09:35")
    pack = payload["pack"]
    assert isinstance(pack, dict) and pack["pack_id"] == "MTP-1-P1"
    totals = payload["totals"]
    assert isinstance(totals, dict)
    ratio = totals["plasma_ratio"]
    assert isinstance(ratio, dict) and ratio["fraction"] == "1"
    assert totals["ratio_compliant"] is True and totals["calcium_doses_due"] == 2
    second = cli_json(db, 0, "--actor", ACTOR, "mtp", "pack", "MTP-1",
                      "--rbc-returned", "2", "--plasma-wasted", "1",
                      "--at", "2026-12-24T09:50")
    totals = second["totals"]
    assert isinstance(totals, dict)
    wastage = totals["wastage_rate"]
    assert isinstance(wastage, dict) and wastage["fraction"] == "1/26"
    text = cli_text(db, 0, "mtp", "summary", "MTP-1")
    assert "2 packs" in text and "ratio compliant" in text and "next pack 3" in text
    refused = cli_json(db, 1, "--actor", ACTOR, "mtp", "deactivate", "MTP-1",
                       "--sbp", "85", "--hr", "125")
    assert refused["error"] == "deactivation_criteria_not_met"
    done = cli_json(db, 0, "--actor", ACTOR, "mtp", "deactivate", "MTP-1",
                    "--sbp", "115", "--hr", "88", "--bleeding-controlled",
                    "--at", "2026-12-24T11:30")
    activation = done["activation"]
    assert isinstance(activation, dict) and activation["status"] == "deactivated"
    assert done["ready"] is True and done["unmet"] == []


def test_noncompliant_pack_exits_one_with_payload(db: Path) -> None:
    activated(db)
    payload = cli_json(db, 1, "--actor", ACTOR, "mtp", "pack", "MTP-1",
                       "--plasma", "0", "--platelet-doses", "0")
    totals = payload["totals"]
    assert isinstance(totals, dict) and totals["ratio_compliant"] is False
    ratio = totals["plasma_ratio"]
    assert isinstance(ratio, dict) and ratio["fraction"] == "0"
    missing = cli_json(db, 1, "mtp", "summary", "MTP-404")
    assert missing["error"] == "mtp_activation_not_found"
    bad = cli_json(db, 2, "--actor", ACTOR, "mtp", "pack", "MTP-1", "--rbc", "-1")
    assert bad["error"] == "red_cells_issued_out_of_range"
