"""EQA CLI: full round, exit codes 0/1/2, exact JSON payloads."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import cli_json, cli_text, run_cli

ACTOR = ("--actor", "tech-1")


def seed_round(db: Path) -> None:
    """Scheme, open distribution, two blind samples, two results."""
    cli_json(db, 0, *ACTOR, "eqa", "scheme-add", "--id", "EQA-1", "--name",
             "Haematology EQA", "--provider", "NEQAS", "--discipline", "haematology",
             "--distributions-per-year", "6", "--enrolled-on", "2026-01-15")
    cli_json(db, 0, *ACTOR, "eqa", "distribution-add", "--id", "DIST-1", "--scheme",
             "EQA-1", "--reference", "2026/11", "--issued-on", "2026-12-01",
             "--closes-on", "2026-12-20")
    for sample_id in ("SMP-1", "SMP-2"):
        cli_json(db, 0, *ACTOR, "eqa", "sample-add", "--id", sample_id,
                 "--distribution", "DIST-1", "--analyte", "haemoglobin", "--unit", "g/L")
    cli_json(db, 0, *ACTOR, "eqa", "distribution-open", "DIST-1", "--at", "2026-12-02T08:00")
    for result_id, sample_id, value in (("RES-1", "SMP-1", "120"), ("RES-2", "SMP-2", "102.5")):
        payload = cli_json(db, 0, *ACTOR, "eqa", "result-record", "--id", result_id,
                           "--distribution", "DIST-1", "--sample", sample_id,
                           "--participant", "LAB-1", "--value", value,
                           "--method", "analyser-x", "--at", "2026-12-10T08:00")
        assert payload["result"]["classification"] is None  # still blind


def evaluate_round(db: Path) -> None:
    cli_json(db, 0, *ACTOR, "eqa", "distribution-submit", "DIST-1",
             "--at", "2026-12-15T08:00")
    poor = cli_json(db, 1, *ACTOR, "eqa", "sample-assign", "SMP-1",
                    "--assigned-value", "100", "--assigned-sd", "5",
                    "--at", "2026-12-22T08:00")
    assert poor["results"][0]["classification"] == "unsatisfactory"
    assert poor["results"][0]["z"] == {"fraction": "4", "numerator": 4,
                                       "denominator": 1, "decimal": "4"}
    cli_json(db, 0, *ACTOR, "eqa", "sample-assign", "SMP-2",
             "--assigned-value", "100", "--assigned-sd", "5", "--at", "2026-12-22T08:05")
    evaluated = cli_json(db, 1, *ACTOR, "eqa", "distribution-evaluate", "DIST-1",
                         "--at", "2026-12-22T09:00")
    assert evaluated["summary"]["worst_classification"] == "unsatisfactory"


@pytest.fixture()
def seeded_db(db: Path) -> Path:
    seed_round(db)
    return db


@pytest.fixture()
def evaluated_db(seeded_db: Path) -> Path:
    evaluate_round(seeded_db)
    return seeded_db


def test_full_round_and_corrective_link(evaluated_db: Path) -> None:
    db = evaluated_db
    shown = cli_json(db, 1, "eqa", "distribution-show", "DIST-1")
    summary: dict[str, Any] = shown["summary"]
    assert (summary["counts"]["satisfactory"], summary["counts"]["unsatisfactory"],
            summary["unlinked_poor"]) == (1, 1, 1)
    results = cli_json(db, 1, "eqa", "results", "--participant", "LAB-1")
    assert results["count"] == 2
    assert results["results"][1]["z"]["fraction"] == "1/2"
    performance = cli_json(db, 1, "eqa", "performance", "--participant", "LAB-1")
    assert performance["overall"]["satisfactory_rate"]["fraction"] == "1/2"
    assert performance["overall"]["mean_z"]["fraction"] == "9/4"
    assert [entry["result_id"] for entry in performance["unlinked_poor"]] == ["RES-1"]
    assert performance["by_analyte"]["haemoglobin"]["counts"]["unsatisfactory"] == 1
    code, text = run_cli(db, "--json", *ACTOR, "eqa", "distribution-close", "DIST-1")
    assert code == 1 and "poor_results_unlinked" in text
    cli_json(db, 0, *ACTOR, "quality", "raise", "--id", "NC-1", "--area", "testing",
             "--severity", "major", "--description", "EQA haemoglobin z 4",
             "--reported-at", "2026-12-22T10:00", "--root-cause", "pipette drift")
    cli_json(db, 0, *ACTOR, "quality", "investigate", "NC-1",
             "--root-cause", "pipette drift")
    cli_json(db, 0, *ACTOR, "quality", "capa-add", "--id", "CAPA-1",
             "--nonconformance", "NC-1", "--kind", "corrective",
             "--description", "recalibrate pipette", "--owner", "quality-1",
             "--due", "2027-01-15")
    linked = cli_json(db, 0, *ACTOR, "eqa", "action-link", "--id", "LINK-1",
                      "--result", "RES-1", "--reason", "z 4 investigated",
                      "--nonconformance", "NC-1", "--capa", "CAPA-1")
    assert linked["link"]["capa_id"] == "CAPA-1"
    actions = cli_json(db, 0, "eqa", "actions", "--result", "RES-1")
    assert actions["count"] == 1
    closed = cli_json(db, 0, *ACTOR, "eqa", "distribution-close", "DIST-1",
                      "--at", "2026-12-23T08:00")
    assert closed["summary"]["distribution"]["status"] == "closed"


def test_listings_and_text_output(seeded_db: Path) -> None:
    db = seeded_db
    schemes = cli_json(db, 0, "eqa", "schemes", "--discipline", "haematology")
    assert schemes["count"] == 1 and schemes["schemes"][0]["provider"] == "NEQAS"
    assert cli_json(db, 0, "eqa", "schemes", "--discipline", "coagulation")["count"] == 0
    distributions = cli_json(db, 0, "eqa", "distributions", "--on", "2026-12-21")
    assert distributions["distributions"][0]["overdue"] is True
    assert cli_json(db, 0, "eqa", "distributions", "--status", "planned")["count"] == 0
    samples = cli_json(db, 0, "eqa", "samples", "DIST-1")
    assert samples["count"] == 2 and samples["samples"][0]["assigned_value"] is None
    text = cli_text(db, 0, "eqa", "results", "--distribution", "DIST-1")
    assert "RES-1\tLAB-1\thaemoglobin\t120 g/L\tunassigned" in text
    assert "no corrective-action links found" in cli_text(db, 0, "eqa", "actions")
    evaluate_round(db)
    text = cli_text(db, 1, "eqa", "performance", "--participant", "LAB-1",
                    "--analyte", "haemoglobin")
    assert "LAB-1\thaemoglobin\tn 2" in text
    assert "z 4 unsatisfactory" in cli_text(db, 1, "eqa", "results", "--analyte",
                                            "haemoglobin")


def test_performance_without_scored_results_exits_one(db: Path) -> None:
    payload = cli_json(db, 1, "eqa", "performance", "--participant", "LAB-9")
    assert payload["overall"]["count"] == 0
    assert payload["overall"]["satisfactory_rate"] is None
    assert payload["by_analyte"] == {} and payload["persistent_analytes"] == []


def test_late_result_scored_poor_exits_one(evaluated_db: Path) -> None:
    db = evaluated_db
    payload = cli_json(db, 1, *ACTOR, "eqa", "result-record", "--id", "RES-3",
                       "--distribution", "DIST-1", "--sample", "SMP-1",
                       "--participant", "LAB-2", "--value", "112.5",
                       "--method", "analyser-y", "--at", "2026-12-23T08:00")
    assert payload["result"]["classification"] == "questionable"
    assert payload["result"]["bias_percent"]["fraction"] == "25/2"
    clean = cli_json(db, 0, *ACTOR, "eqa", "result-record", "--id", "RES-4",
                     "--distribution", "DIST-1", "--sample", "SMP-2",
                     "--participant", "LAB-2", "--value", "110",
                     "--method", "analyser-y", "--at", "2026-12-23T08:05")
    assert clean["result"]["classification"] == "satisfactory"  # z exactly 2


def test_cancel_and_invalid_input_exit_two(seeded_db: Path) -> None:
    db = seeded_db
    cancelled = cli_json(db, 0, *ACTOR, "eqa", "distribution-cancel", "DIST-1",
                         "--at", "2026-12-11T08:00")
    assert cancelled["summary"]["distribution"]["status"] == "cancelled"
    for argv, expected, code_text in (
            (("eqa", "schemes", "--discipline", "astrology"), 2, "unknown_discipline"),
            (("eqa", "distribution-show", "DIST-9"), 1, "distribution_not_found"),
            (("eqa", "samples", "DIST-9"), 1, "distribution_not_found"),
            (("eqa", "results", "--distribution", "DIST-9"), 1, "distribution_not_found"),
            (("eqa", "actions", "--result", "RES-9"), 1, "result_not_found")):
        code, text = run_cli(db, "--json", *argv)
        assert code == expected and code_text in text
    code, text = run_cli(db, "--json", "eqa", "scheme-add", "--id", "EQA-2",
                         "--name", "X", "--provider", "Y", "--discipline", "haematology",
                         "--distributions-per-year", "6")
    assert code == 2 and "blank_actor" in text
    code, text = run_cli(db, "--json", *ACTOR, "eqa", "result-record", "--id", "RES-9",
                         "--distribution", "DIST-1", "--sample", "SMP-1",
                         "--participant", "LAB-1", "--value", "not-a-number",
                         "--method", "analyser-x")
    assert code == 2 and "invalid_value" in text


def test_read_verbs_need_no_operator_role(seeded_db: Path) -> None:
    db = seeded_db
    cli_json(db, 0, "--actor", "admin-1", "operator", "add", "--actor-name", "admin-1",
             "--role", "admin")
    # Reads stay open to an unregistered name; mutations are refused.
    assert cli_json(db, 0, "eqa", "schemes")["count"] == 1
    code, _ = run_cli(db, "--json", "eqa", "performance", "--participant", "LAB-1")
    assert code == 1  # unscored payload, not a permission refusal
    code, text = run_cli(db, "--json", "--actor", "stranger", "eqa", "scheme-add",
                         "--id", "EQA-2", "--name", "X", "--provider", "Y",
                         "--discipline", "haematology", "--distributions-per-year", "6")
    assert code == 1 and "permission_denied" in text


def test_empty_results_listing_is_clean_exit(db: Path) -> None:
    assert cli_text(db, 0, "eqa", "results") == "no EQA results found\n"
    payload = cli_json(db, 0, "eqa", "results", "--participant", "LAB-404")
    assert payload == {"count": 0, "results": []}



def test_persistent_poor_analyte_named_in_performance_text(seeded_db: Path) -> None:
    # A second unsatisfactory haemoglobin result (z 4 again) makes the
    # analyte persistently poor, which the text line must spell out.
    cli_json(seeded_db, 0, *ACTOR, "eqa", "sample-add", "--id", "SMP-3", "--distribution",
             "DIST-1", "--analyte", "haemoglobin", "--unit", "g/L")
    cli_json(seeded_db, 0, *ACTOR, "eqa", "result-record", "--id", "RES-5", "--distribution",
             "DIST-1", "--sample", "SMP-3", "--participant", "LAB-1", "--value", "120",
             "--method", "analyser-x", "--at", "2026-12-11T08:00")
    cli_json(seeded_db, 0, *ACTOR, "eqa", "distribution-submit", "DIST-1",
             "--at", "2026-12-15T08:00")
    for sample_id in ("SMP-1", "SMP-3"):
        cli_json(seeded_db, 1, *ACTOR, "eqa", "sample-assign", sample_id,
                 "--assigned-value", "100", "--assigned-sd", "5",
                 "--at", "2026-12-22T08:00")
    cli_json(seeded_db, 0, *ACTOR, "eqa", "sample-assign", "SMP-2", "--assigned-value", "100",
             "--assigned-sd", "5", "--at", "2026-12-22T08:05")
    cli_json(seeded_db, 1, *ACTOR, "eqa", "distribution-evaluate", "DIST-1",
             "--at", "2026-12-22T09:00")
    payload = cli_json(seeded_db, 1, "eqa", "performance", "--participant", "LAB-1")
    assert payload["persistent_analytes"] == ["haemoglobin"]
    analyte = payload["by_analyte"]["haemoglobin"]  # type: ignore[index]
    assert analyte["persistent_poor"] is True
    assert analyte["persistent_reasons"] == ["unsatisfactory_two_of_last_three"]
    text = cli_text(seeded_db, 1, "eqa", "performance", "--participant", "LAB-1")
    assert "persistent poor: unsatisfactory_two_of_last_three" in text
