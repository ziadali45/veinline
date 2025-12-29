"""CLI: cold-chain qualify/mapping/summary exit contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline import cold_chain as cc
from veinline.roles import is_mutation


@pytest.fixture()
def seeded(db: Path) -> Path:
    cli_json(db, 0, "--actor", ACTOR, "equipment", "add", "--id", "EQ-1",
             "--kind", "fridge", "--serial", "FR-1", "--location", "Cold room",
             "--maintenance-due", "2027-06-01")
    return db


def checks(stage: cc.QualificationStage, *, fail_first: bool = False) -> str:
    return ",".join(f"{item}:{'fail' if fail_first and index == 0 else 'pass'}"
                    for index, item in enumerate(cc.PROTOCOLS[stage]))


def qualify(db: Path, stage: cc.QualificationStage, expect: int = 0,
            **overrides: str) -> dict[str, object]:
    values = {"--id": f"Q-{stage.value.upper()}", "--equipment": "EQ-1",
              "--component-type": "red_cells", "--stage": stage.value,
              "--performed-at": "2026-12-24T09:30", "--checks": checks(stage),
              "--setpoint": "4", "--alarm-low": "3", "--alarm-high": "5.5",
              "--alarm-delay-minutes": "5"}
    values.update(overrides)
    argv = [part for pair in values.items() for part in pair]
    return cli_json(db, expect, "--actor", ACTOR, "cold-chain", "qualify", *argv)


def mapping(db: Path, expect: int = 0, *, warm: bool = False) -> dict[str, object]:
    hot = "P3:9,9" if warm else "P3:5,6"
    return cli_json(db, expect, "--actor", ACTOR, "cold-chain", "mapping",
                    "--id", "MAP-1", "--equipment", "EQ-1", "--component-type", "red_cells",
                    "--started-at", "2026-12-24T10:00", "--interval-minutes", "30",
                    "--probe", "P1:3,4", "--probe", "P2:4,5", "--probe", hot)


def test_qualify_mapping_summary_happy_path(seeded: Path) -> None:
    for stage in cc.QualificationStage:
        payload = qualify(seeded, stage)
        record = payload["qualification"]
        assert record["qualified"] is True and record["outcome"] == "qualified"  # type: ignore[index]
        assert record["alarm_low_margin_celsius"] == "1"  # type: ignore[index]
        assert record["alarm_high_margin_celsius"] == "1/2"  # type: ignore[index]
    study = mapping(seeded)["mapping"]
    assert study["qualified"] is True and study["mean_celsius"] == "9/2"  # type: ignore[index]
    assert study["hot_probe"] == "P3" and study["degree_hours_total"] == "0"  # type: ignore[index]
    assert len(study["probes"]) == 3  # type: ignore[index,arg-type]
    payload = cli_json(seeded, 0, "cold-chain", "summary", "--on", "2026-12-24")
    assert payload["qualified_count"] == 1 and payload["needs_attention"] is False
    assert payload["standings"][0]["next_due_on"] == "2027-06-01"  # type: ignore[index]
    assert "qualified" in cli_text(seeded, 0, "cold-chain", "summary",
                                   "--on", "2026-12-24", "--equipment", "EQ-1")
    overdue = cli_json(seeded, 1, "cold-chain", "summary", "--on", "2027-06-02")
    assert overdue["overdue_count"] == 1 and overdue["needs_attention"] is True


def test_failed_qualification_and_mapping_exit_1_with_payload(seeded: Path) -> None:
    payload = qualify(seeded, cc.QualificationStage.IQ, expect=1,
                      **{"--checks": checks(cc.QualificationStage.IQ, fail_first=True)})
    record = payload["qualification"]
    assert record["qualified"] is False  # type: ignore[index]
    assert record["reason_codes"] == ["protocol_check_failed"]  # type: ignore[index]
    assert record["next_due_on"] is None  # type: ignore[index]
    study = mapping(seeded, expect=1, warm=True)["mapping"]
    assert study["qualified"] is False  # type: ignore[index]
    assert "mapping_readings_out_of_band" in study["reason_codes"]  # type: ignore[index,operator]
    summary = cli_json(seeded, 1, "cold-chain", "summary", "--on", "2026-12-24")
    assert summary["standings"][0]["reason_codes"] == [  # type: ignore[index]
        "iq_failed", "oq_missing", "pq_missing", "mapping_failed"]


def test_alarm_failure_is_a_verdict_not_an_error(seeded: Path) -> None:
    payload = qualify(seeded, cc.QualificationStage.IQ, expect=1,
                      **{"--alarm-high": "5.75", "--alarm-delay-minutes": "30"})
    assert payload["qualification"]["reason_codes"] == [  # type: ignore[index]
        "alarm_high_margin_too_small", "alarm_delay_too_long"]


def test_input_errors_exit_2_and_prerequisite_exit_1(seeded: Path) -> None:
    bad = qualify(seeded, cc.QualificationStage.IQ, expect=2, **{"--checks": "nonsense"})
    assert bad["error"] == "bad_checks"
    bad = qualify(seeded, cc.QualificationStage.IQ, expect=2, **{"--setpoint": "warm"})
    assert bad["error"] == "bad_setpoint"
    blocked = qualify(seeded, cc.QualificationStage.PQ, expect=1)
    assert blocked["error"] == "qualification_prerequisite_missing"
    payload = cli_json(seeded, 2, "--actor", ACTOR, "cold-chain", "mapping",
                       "--id", "MAP-9", "--equipment", "EQ-1",
                       "--component-type", "red_cells", "--interval-minutes", "30",
                       "--probe", "P1", "--probe", "P2:3,4", "--probe", "P3:3,4")
    assert payload["error"] == "bad_probe"


def test_blank_actor_and_mutation_classification(seeded: Path) -> None:
    assert_blank_actor(seeded, "cold-chain", "qualify", "--id", "Q-1", "--equipment", "EQ-1",
                       "--component-type", "red_cells", "--stage", "iq",
                       "--checks", checks(cc.QualificationStage.IQ), "--setpoint", "4",
                       "--alarm-low", "3", "--alarm-high", "5.5",
                       "--alarm-delay-minutes", "5")
    assert is_mutation(["qualify"], "cold-chain")
    assert is_mutation(["mapping"], "cold-chain")
    assert not is_mutation(["summary"], "cold-chain")
    empty = cli_json(seeded, 1, "cold-chain", "summary", "--on", "2026-12-24")
    assert empty["standings"][0]["reason_codes"] == ["never_qualified"]  # type: ignore[index]
