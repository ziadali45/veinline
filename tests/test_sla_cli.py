"""CLI: sla define/measure/scorecard exit contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation


@pytest.fixture()
def seeded(db: Path) -> Path:
    cli_json(db, 0, "--actor", ACTOR, "hospital", "add", "--id", "H-1",
             "--name", "North General")
    cli_json(db, 0, "--actor", ACTOR, "billing", "price-list-add", "--id", "PL-1",
             "--effective-from", "2026-12-01", "--price", "red_cells:18250")
    cli_json(db, 0, "--actor", ACTOR, "billing", "contract-add", "--id", "CON-1",
             "--hospital", "H-1", "--price-list", "PL-1",
             "--starts-on", "2026-12-01")
    return db


def _argv(values: dict[str, str]) -> list[str]:
    return [part for pair in values.items() for part in pair]


def scorecard(db: Path, expect: int) -> dict[str, object]:
    return cli_json(db, expect, "sla", "scorecard", "--hospital", "H-1",
                    "--month", "2026-12")


def scorecard_text(db: Path) -> str:
    return cli_text(db, 1, "sla", "scorecard", "--hospital", "H-1",
                    "--month", "2026-12")


def define(db: Path, expect: int = 0, **overrides: str) -> dict[str, object]:
    values = {"--id": "SLA-1", "--hospital": "H-1", "--contract": "CON-1",
              "--effective-from": "2026-12-01", "--effective-to": "2026-12-31",
              "--emergency-minutes": "240", "--urgent-minutes": "1440",
              "--routine-minutes": "4320", "--fill-rate-target": "95",
              "--on-time-target": "90", "--monthly-fee-minor": "100000"}
    values.update(overrides)
    return cli_json(db, expect, "--actor", ACTOR, "sla", "define", *_argv(values))


def measure(db: Path, expect: int = 0, **overrides: str) -> dict[str, object]:
    values = {"--id": "M-1", "--sla": "SLA-1", "--period-start": "2026-12-01",
              "--period-end": "2026-12-31", "--measured-at": "2027-01-02T09:00"}
    values.update(overrides)
    return cli_json(db, expect, "--actor", ACTOR, "sla", "measure", *_argv(values))


def test_define_measure_scorecard_no_activity(seeded: Path) -> None:
    payload = define(seeded)["sla"]
    assert payload["fill_rate_target"] == "19/20"  # type: ignore[index]
    assert payload["delivery_minutes"]["emergency"] == 240  # type: ignore[index]
    assert payload["monthly_fee"] == "1000.00"  # type: ignore[index]
    card = scorecard(seeded, 1)
    assert card["missing_count"] == 1 and card["needs_attention"] is True
    record = measure(seeded)["measurement"]
    assert record["status"] == "no_activity" and record["breached"] is False  # type: ignore[index]
    assert record["fill_rate"] is None and len(record["by_urgency"]) == 3  # type: ignore[index,arg-type]
    card = scorecard(seeded, 1)
    assert card["measured_count"] == 1 and card["needs_attention"] is True
    assert "no_activity" in scorecard_text(seeded)


def test_breached_measure_and_scorecard_exit_1(seeded: Path) -> None:
    define(seeded)
    cli_json(seeded, 0, "--actor", ACTOR, "order", "place", "--id", "ORD-1",
             "--hospital", "H-1", "--urgency", "emergency",
             "--placed-at", "2026-12-24T09:00", "--required-by", "2026-12-24T21:00",
             "--placed-by", "lab-north", "--line", "red_cells:A+:PAT-77:2")
    record = measure(seeded, expect=1)["measurement"]
    assert record["status"] == "breached" and record["breached"] is True  # type: ignore[index]
    assert record["reason_codes"] == [  # type: ignore[index]
        "fill_rate_breach", "on_time_breach", "emergency_delivery_breach"]
    assert record["fill_rate"] == "0" and record["credit_minor"] == 20000  # type: ignore[index]
    assert record["credit"] == "200.00"  # type: ignore[index]
    assert record["credit_earned_minor"] == 20000  # type: ignore[index]
    assert record["credit_cap_minor"] == 25000  # type: ignore[index]
    assert record["credit_capped"] is False  # type: ignore[index]
    assert [line["breach_code"] for line in record["credit_breakdown"]] == [  # type: ignore[index,union-attr]
        "fill_rate_breach", "on_time_breach", "emergency_delivery_breach"]
    card = scorecard(seeded, 1)
    assert card["breached_count"] == 1 and card["total_credit_minor"] == 20000
    assert card["previous_credit_minor"] is None
    assert card["credit_delta_minor"] is None
    assert "breached" in scorecard_text(seeded)


def test_input_errors_exit_2_and_conflicts_exit_1(seeded: Path) -> None:
    bad = define(seeded, expect=2, **{"--fill-rate-target": "high"})
    assert bad["error"] == "bad_fill_rate_target"
    bad = define(seeded, expect=2, **{"--emergency-minutes": "2000"})
    assert bad["error"] == "emergency_minutes_out_of_range"
    define(seeded)
    conflict = define(seeded, expect=1, **{"--id": "SLA-2"})
    assert conflict["error"] == "sla_overlap"
    bad = cli_json(seeded, 2, "sla", "scorecard", "--hospital", "H-1",
                   "--month", "Dec-2026")
    assert bad["error"] == "bad_month"
    open_period = measure(seeded, expect=1, **{"--measured-at": "2026-12-31T09:00"})
    assert open_period["error"] == "sla_measurement_period_open"


def test_blank_actor_and_mutation_classification(seeded: Path) -> None:
    assert_blank_actor(seeded, "sla", "define", "--id", "SLA-1", "--hospital", "H-1",
                       "--contract", "CON-1", "--effective-from", "2026-12-01",
                       "--emergency-minutes", "240", "--urgent-minutes", "1440",
                       "--routine-minutes", "4320", "--fill-rate-target", "95",
                       "--on-time-target", "90", "--monthly-fee-minor", "100000")
    assert is_mutation(["define"], "sla")
    assert is_mutation(["measure"], "sla")
    assert not is_mutation(["scorecard"], "sla")
