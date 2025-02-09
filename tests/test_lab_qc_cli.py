"""CLI: qc lot-add/lots/run/runs/status/chart-summary and exit codes."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, run_cli
from veinline.roles import is_mutation

LOT = ("qc", "lot-add", "--id", "QC-1", "--test", "hiv_nat", "--level", "normal",
       "--lot-number", "QC-2026-114", "--target-mean", "100", "--target-sd", "5",
       "--unit", "S/CO", "--expiry", "2027-06-30", "--at", "2026-12-20T08:00")


def add_lot(db: Path) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, *LOT)


def run_value(db: Path, value: str, at: str, expect: int) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "qc", "run", "QC-1",
                    "--value", value, "--at", at)


def test_lot_add_and_listing(db: Path) -> None:
    payload = add_lot(db)
    lot = payload["lot"]
    assert isinstance(lot, dict)
    assert lot["target_mean"] == "100" and lot["expired"] is False
    listing = cli_json(db, 0, "qc", "lots", "--test", "hiv_nat", "--on", "2026-12-24")
    assert listing["count"] == 1
    assert "QC-1" in cli_text(db, 0, "qc", "lots", "--level", "normal")
    assert cli_json(db, 0, "qc", "lots", "--level", "high")["count"] == 0


def test_run_exit_codes_follow_the_verdict(db: Path) -> None:
    add_lot(db)
    accepted = run_value(db, "102.5", "2026-12-21T08:00", 0)
    evaluation = accepted["evaluation"]
    assert isinstance(evaluation, dict) and evaluation["verdict"] == "accept"
    warning = run_value(db, "112.5", "2026-12-22T08:00", 1)  # z = 2.5
    evaluation = warning["evaluation"]
    assert isinstance(evaluation, dict)
    assert evaluation["verdict"] == "warning" and evaluation["rules"] == ["1-2s"]
    z = evaluation["z"]
    assert isinstance(z, dict) and z["fraction"] == "5/2" and z["decimal"] == "2.5"
    rejected = run_value(db, "112.5", "2026-12-23T08:00", 1)  # second 2.5: 2-2s
    evaluation = rejected["evaluation"]
    assert isinstance(evaluation, dict)
    assert evaluation["verdict"] == "reject"
    assert evaluation["rules"] == ["1-2s", "2-2s"]
    text = cli_text(db, 0, "qc", "runs", "QC-1")
    assert text.count("QCR-QC-1-") == 3 and "reject" in text


def test_status_and_chart_summary(db: Path) -> None:
    add_lot(db)
    empty = cli_json(db, 0, "qc", "status", "--test", "hiv_nat", "--on", "2026-12-24")
    assert empty["overall"] == "no_runs" and empty["blocking"] is False
    run_value(db, "112.5", "2026-12-21T08:00", 1)
    run_value(db, "112.5", "2026-12-22T08:00", 1)
    status = cli_json(db, 1, "qc", "status", "--test", "hiv_nat", "--on", "2026-12-24")
    assert status["overall"] == "reject" and status["blocking"] is True
    assert "hiv_nat\treject" in cli_text(db, 1, "qc", "status", "--on", "2026-12-24")
    chart = cli_json(db, 1, "qc", "chart-summary", "QC-1")
    summary = chart["summary"]
    assert isinstance(summary, dict) and summary["count"] == 2
    mean = summary["mean"]
    assert isinstance(mean, dict) and mean["decimal"] == "112.5"
    assert summary["sd"] == "0" and summary["cv_percent"] == "0"
    bias = summary["bias_percent"]
    assert isinstance(bias, dict) and bias["decimal"] == "12.5"
    run_value(db, "100", "2026-12-23T08:00", 0)
    assert cli_json(db, 0, "qc", "status", "--test", "hiv_nat")["overall"] == "accept"
    last = cli_json(db, 0, "qc", "chart-summary", "QC-1", "--last", "1")
    summary = last["summary"]
    assert isinstance(summary, dict) and summary["count"] == 1
    assert summary["sd"] is None


def test_unusable_input_exits_two(db: Path) -> None:
    add_lot(db)
    code, text = run_cli(db, "--json", "--actor", ACTOR, "qc", "run", "QC-1",
                         "--value", "abc", "--at", "2026-12-21T08:00")
    assert code == 2 and "invalid_value" in text
    code, text = run_cli(db, "--json", "--actor", ACTOR, "qc", "run", "QC-X",
                         "--value", "100", "--at", "2026-12-21T08:00")
    assert code == 1 and "qc_lot_not_found" in text
    code, text = run_cli(db, "--json", "qc", "status", "--test", "glucose")
    assert code == 2 and "unknown_test_code" in text
    code, text = run_cli(db, "--json", "qc", "runs", "QC-1", "--limit", "0")
    assert code == 2 and "bad_page" in text
    code, text = run_cli(db, "--json", "--actor", ACTOR, *LOT[:2], "--id", "QC-2",
                         *LOT[4:], "--target-sd", "0")
    assert code == 2 and "target_sd_not_positive" in text


def test_qc_reads_are_not_mutations_for_roles() -> None:
    assert is_mutation(["status"], "qc") is False
    assert is_mutation(["status"], "hospital") is True
    assert is_mutation(["runs"], "qc") is False
    assert is_mutation(["chart-summary"], "qc") is False
    assert is_mutation(["run"], "qc") is True
    assert is_mutation(["lot-add"], "qc") is True
