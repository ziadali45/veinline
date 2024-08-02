"""CLI flows: antibodies, summary, lookback, positive side effects."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import cli_json, cli_text
from testing_cli_helpers import lab_json, make_cli_db, seed_cli


@pytest.fixture()
def cli_db(db: Path) -> Path:
    return make_cli_db(db)


def test_antibodies_and_summary_commands(cli_db: Path) -> None:
    assert "no identified antibodies" in cli_text(cli_db, 0, "test", "antibodies", "D-1")
    seed_cli(cli_db, "antibody")
    antibodies = cli_json(cli_db, 0, "test", "antibodies", "D-1")
    assert antibodies["count"] == 1
    assert antibodies["antibodies"][0]["specificity"] == "anti-D"
    assert antibodies["antibodies"][0]["identified_on"] == "2026-12-20"
    summary = cli_json(cli_db, 0, "test", "summary")
    assert summary["total_results"] == 4
    assert summary["confirmed_positives"] == []  # antibody is not an infectious marker
    assert summary["open_lookbacks"] == 0
    out = cli_text(
        cli_db, 0, "test", "summary", "--from", "2026-12-20T00:00", "--to", "2026-12-21T00:00"
    )
    assert "total results: 4" in out
    assert "antibody_screen\tconfirmatory\treactive\t1" in out


def test_lookback_list_and_resolve_commands(cli_db: Path) -> None:
    seed_cli(cli_db, "lookback")
    listing = cli_json(cli_db, 0, "test", "lookback", "list", "--status", "open")
    assert listing["count"] == 1
    case = listing["cases"][0]
    assert case["prior_donation_id"] == "P-1"
    assert case["priority"] == "high"
    assert case["test_code"] == "hiv_nat"
    assert "open\thigh\thiv_nat" in cli_text(cli_db, 0, "test", "lookback", "list")
    resolved = lab_json(
        cli_db,
        0,
        "lookback",
        "resolve",
        case["case_id"],
        "--outcome",
        "confirmed",
        "--notes",
        "archive sample reactive",
        "--at",
        "2026-12-22T09:00",
    )
    assert resolved["status"] == "confirmed"
    assert resolved["units_discarded"] == ["U-PRIOR"]
    assert resolved["resolved_at"] == "2026-12-22T09:00:00+00:00"
    refused = lab_json(
        cli_db,
        1,
        "lookback",
        "resolve",
        case["case_id"],
        "--outcome",
        "cleared",
        "--notes",
        "too late",
    )
    assert refused["error"] == "invalid_lookback_transition"
    summary = cli_json(cli_db, 0, "test", "summary")
    assert summary["confirmed_positives"] == [{"donations": 1, "test_code": "hiv_nat"}]
    assert summary["lookbacks"] == [{"count": 1, "status": "confirmed", "test_code": "hiv_nat"}]


def test_record_confirmed_positive_reports_side_effects(cli_db: Path) -> None:
    seed_cli(cli_db, "prior")
    steps = [
        ("initial", "reactive", "2026-12-20T15:00"),
        ("repeat", "reactive", "2026-12-20T16:00"),
        ("repeat", "negative", "2026-12-20T17:00"),
        ("confirmatory", "reactive", "2026-12-20T18:00"),
    ]
    final: dict[str, Any] = {}
    for stage, result, at in steps:
        final = lab_json(
            cli_db,
            0,
            "record",
            "DON-1",
            "--code",
            "syphilis",
            "--stage",
            stage,
            "--result",
            result,
            "--performed-at",
            at,
        )
    assert final["donation_status"] == "discarded"
    assert final["units_discarded"] == ["U-1"]
    assert final["donor_permanently_deferred"] is True
    assert len(final["lookback_case_ids"]) == 1
