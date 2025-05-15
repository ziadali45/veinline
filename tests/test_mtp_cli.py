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
