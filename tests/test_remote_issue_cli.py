"""Remote-issue CLI: issue/stock/summary exits 0, 1 with payload, 2."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, fraction_at
from veinline.roles import is_mutation

ISSUE = (
    "remote-issue", "issue", "--id", "RI-1", "--fridge-id", "FRIDGE-THEATRE",
    "--site-name", "Theatre fridge", "--patient-ref", "PAT-1",
    "--patient-group", "A+", "--units-requested", "2",
    "--expiring-within-48h", "1", "--units-received", "100",
    "--expired-wasted", "2", "--temperature-wasted", "1", "--damaged-wasted", "1",
    "--expected-daily-use", "3/2", "--sample-age-minutes", "600",
    "--shortest-unit-expiry-hours", "96", "--antibody-screen-negative",
    "--patient-group-confirmed", "--alarm-acknowledged",
    "--at", "2026-12-26T09:00")


def _variant(**values: str) -> tuple[str, ...]:
    rewritten, previous = [], ""
    for part in ISSUE:
        rewritten.append(values.get(previous, part))
        previous = part
    return tuple(rewritten)


def test_issue_eligible_payload_exact(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, *ISSUE)
    assert payload["eligible"] is True and payload["alert"] is False
    assert fraction_at(payload, "par", "fill_rate") == "1"
    assert fraction_at(payload, "replenishment", "days_of_cover_after") == "32/3"
    assert fraction_at(payload, "wastage", "wastage_rate") == "1/25"
    assert fraction_at(payload, "temperature", "monitoring_completeness") == "1"
    allocation = payload["allocation"]
    assert isinstance(allocation, dict)
    assert allocation["lines"] == [{"group": "A+", "units": 2}]
    assert allocation["o_neg_reserved_units"] == 4
    stock = payload["stock"]
    assert isinstance(stock, dict) and stock["stock_id"] == "RI-1-STOCK"
    text = cli_text(db, 0, "--actor", ACTOR, *_variant(**{"--id": "RI-2"}))
    assert "par at_par 18/18" in text and "eligible True" in text


def test_issue_below_par_excursion_and_ineligible_exit_one(db: Path) -> None:
    below = cli_json(db, 1, "--actor", ACTOR,
                     *_variant(**{"--id": "RI-1"}), "--a-pos-on-hand", "3")
    par = below["par"]
    assert isinstance(par, dict) and par["status"] == "below_par"
    assert par["below_par_groups"] == ["A+"]
    assert below["eligible"] is True and below["fridge_alert"] is True
    excursion = cli_json(
        db, 1, "--actor", ACTOR, *_variant(**{"--id": "RI-2",
                                              "--fridge-id": "FRIDGE-ED"}),
        "--max-temperature", "6.5", "--current-temperature", "6.5",
        "--minutes-out-of-band", "10", "--longest-excursion-minutes", "10")
    temperature = excursion["temperature"]
    assert isinstance(temperature, dict)
    assert temperature["excursion"] is True
    assert temperature["quarantine"] is False
    assert fraction_at(excursion, "temperature", "max_deviation_celsius") == "1/2"
    ineligible = cli_json(db, 1, "--actor", ACTOR,
                          *_variant(**{"--id": "RI-3",
                                       "--sample-age-minutes": "4320"}))
    assert ineligible["eligible"] is False
    assert ineligible["reason_codes"] == ["sample_expired"]


def test_issue_bad_input_exits_two(db: Path) -> None:
    assert_blank_actor(db, *ISSUE)
    bad_group = _variant(**{"--patient-group": "X+"})
    assert cli_json(db, 2, "--actor", ACTOR, *bad_group)["error"] == \
        "unknown_blood_group"
    bad_temp = (*ISSUE, "--max-temperature", "warm")
    assert cli_json(db, 2, "--actor", ACTOR, *bad_temp)["error"] == \
        "bad_max_temperature"
    incoherent = (*ISSUE, "--expired-wasted", "99")
    assert cli_json(db, 2, "--actor", ACTOR, *incoherent)["error"] == \
        "wastage_exceeds_received"
    cli_json(db, 0, "--actor", ACTOR, *ISSUE)
    assert cli_json(db, 1, "--actor", ACTOR, *ISSUE)["error"] == \
        "duplicate_remote_stock"


def test_stock_and_summary_reads_exit_one_on_alert(db: Path) -> None:
    assert "no remote fridges" in cli_text(db, 0, "remote-issue", "stock")
    assert cli_json(db, 0, "remote-issue", "summary")["count"] == 0
    cli_json(db, 0, "--actor", ACTOR, *ISSUE)
    cli_json(db, 1, "--actor", ACTOR,
             *_variant(**{"--id": "RI-2", "--fridge-id": "FRIDGE-ED"}),
             "--o-neg-on-hand", "0")
    stock = cli_json(db, 1, "remote-issue", "stock")
    assert stock["count"] == 2 and stock["alert_fridges"] == ["FRIDGE-ED"]
    one = cli_json(db, 0, "remote-issue", "stock", "FRIDGE-THEATRE")
    assert one["count"] == 1 and one["alert_fridges"] == []
    assert cli_json(db, 1, "remote-issue", "stock", "FRIDGE-X")["error"] == \
        "fridge_not_found"
    summary = cli_json(db, 1, "remote-issue", "summary")
    assert summary["below_par_fridges"] == ["FRIDGE-ED"]
    assert summary["critical_fridges"] == ["FRIDGE-ED"]
    assert summary["issues_total"] == 2 and summary["eligible_issues"] == 2
    assert fraction_at(summary, "fill_rate") == "8/9"
    assert fraction_at(summary, "wastage_rate") == "1/25"
    text = cli_text(db, 1, "remote-issue", "summary")
    assert "below-par FRIDGE-ED" in text and "issues 2/2 eligible" in text


def test_roles_classify_issue_as_mutation_stock_summary_as_reads() -> None:
    assert is_mutation(["issue"], "remote-issue") is True
    assert is_mutation(["stock"], "remote-issue") is False
    assert is_mutation(["summary"], "remote-issue") is False
