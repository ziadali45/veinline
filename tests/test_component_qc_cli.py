"""CLI: component-qc sample/summary exit contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, seed_unit
from veinline.roles import is_mutation
from veinline.store import Store

RED_MEASURES = ("volume_ml=280", "haemoglobin_g=52", "haematocrit=0.60",
                "leucocyte_count_1e6=0.3")


@pytest.fixture()
def seeded(db: Path) -> Path:
    with Store(db) as store:
        seed_unit(store, "RC-1", None, status="available")
    return db


def sample(db: Path, expect: int = 0, *, sample_id: str = "QC-1", unit: str = "RC-1",
           measures: tuple[str, ...] = RED_MEASURES,
           actor: str | None = ACTOR) -> dict[str, object]:
    argv = [part for measure in measures for part in ("--measure", measure)]
    prefix = ["--actor", actor] if actor else []
    return cli_json(db, expect, *prefix, "component-qc", "sample", "--id", sample_id,
                    "--unit", unit, "--sampled-at", "2026-12-24T10:00", *argv)


def test_sample_pass_payload_and_summary_in_control(seeded: Path) -> None:
    payload = sample(seeded)
    record = payload["sample"]
    assert record["passed"] is True and record["outcome"] == "pass"  # type: ignore[index]
    assert record["component_type"] == "red_cells"  # type: ignore[index]
    measurements = record["measurements"]  # type: ignore[index]
    assert len(measurements) == 4  # type: ignore[arg-type]
    assert measurements[2]["value"] == "3/5"  # type: ignore[index]
    assert measurements[2]["upper_limit"] == "7/10"  # type: ignore[index]
    summary = cli_json(seeded, 0, "component-qc", "summary", "--month", "2026-12",
                       "--component-type", "red_cells")
    assert summary["needs_attention"] is False
    assert (summary["production"], summary["required"], summary["sampled"]) == (1, 1, 1)
    standing = summary["standings"][0]  # type: ignore[index]
    assert standing["sampled_fraction"]["fraction"] == "1"  # type: ignore[index]
    haemoglobin = standing["parameters"][1]  # type: ignore[index]
    assert haemoglobin["pass_rate"]["fraction"] == "1"  # type: ignore[index]
    assert haemoglobin["criterion"]["fraction"] == "9/10"  # type: ignore[index]
    assert haemoglobin["mean"]["fraction"] == "52"  # type: ignore[index]
    assert haemoglobin["cpk"] is None and haemoglobin["capability"] == "not_assessed"  # type: ignore[index]
    text = cli_text(seeded, 0, "component-qc", "summary", "--month", "2026-12",
                    "--component-type", "red_cells")
    assert "red_cells\tproduction 1\trequired 1\tsampled 1" in text
    assert "haemoglobin_g\t1/1 in specification" in text


def test_failed_sample_exits_1_with_full_payload(seeded: Path) -> None:
    measures = tuple("haemoglobin_g=35" if item.startswith("haemoglobin") else item
                     for item in RED_MEASURES)
    payload = sample(seeded, 1, measures=measures)
    record = payload["sample"]
    assert record["passed"] is False  # type: ignore[index]
    assert record["reason_codes"] == ["haemoglobin_g_out_of_spec"]  # type: ignore[index]
    summary = cli_json(seeded, 1, "component-qc", "summary", "--month", "2026-12",
                       "--component-type", "red_cells")
    standing = summary["standings"][0]  # type: ignore[index]
    assert standing["reason_codes"] == ["haemoglobin_g_criterion_missed"]  # type: ignore[index]
    assert standing["criterion_failures"] == 1  # type: ignore[index]


def test_summary_shortfall_exits_1(seeded: Path) -> None:
    with Store(seeded) as store:
        for index in range(2, 7):
            seed_unit(store, f"RC-{index}", None, status="available")
    sample(seeded)
    summary = cli_json(seeded, 1, "component-qc", "summary", "--month", "2026-12")
    assert summary["count"] == 5 and summary["needs_attention"] is True
    red = next(item for item in summary["standings"]  # type: ignore[union-attr]
               if item["component_type"] == "red_cells")
    assert (red["production"], red["required"], red["shortfall"]) == (6, 4, 3)
    assert red["reason_codes"] == ["sampling_shortfall"]


def test_sample_text_line(seeded: Path) -> None:
    argv = [part for measure in RED_MEASURES for part in ("--measure", measure)]
    text = cli_text(seeded, 0, "--actor", ACTOR, "component-qc", "sample",
                    "--id", "QC-1", "--unit", "RC-1",
                    "--sampled-at", "2026-12-24T10:00", *argv)
    assert text.strip() == ("QC-1\tRC-1\tred_cells\tpass\t"
                            "4/4 parameters in specification")


def test_unusable_input_exits_2(seeded: Path) -> None:
    assert sample(seeded, 2, measures=("volume_ml",))["error"] == "bad_measure"
    assert sample(seeded, 2, measures=(*RED_MEASURES, "ph=7"))["error"] == (
        "parameter_not_sampled")
    assert sample(seeded, 2, measures=RED_MEASURES[:-1])["error"] == "measurements_missing"
    percent = tuple("haematocrit=60" if item.startswith("haematocrit") else item
                    for item in RED_MEASURES)
    assert sample(seeded, 2, measures=percent)["error"] == "implausible_haematocrit"
    assert sample(seeded, 2, measures=("weight=1",))["error"] == "unknown_qc_parameter"
    bad_value = tuple("volume_ml=wide" if item.startswith("volume") else item
                      for item in RED_MEASURES)
    assert sample(seeded, 2, measures=bad_value)["error"] == "bad_volume_ml"
    assert cli_json(seeded, 2, "component-qc", "summary",
                    "--month", "2026-13")["error"] == "bad_month"
    assert cli_json(seeded, 2, "component-qc", "summary", "--month", "2026-12",
                    "--component-type", "serum")["error"] == "unknown_component_type"


def test_state_conflicts_exit_1_and_blank_actor_exits_2(seeded: Path) -> None:
    assert sample(seeded, 1, unit="RC-404")["error"] == "unit_not_found"
    sample(seeded)
    assert sample(seeded, 1, sample_id="QC-2")["error"] == "unit_already_sampled"
    assert sample(seeded, 1, sample_id="QC-1", unit="RC-404")["error"] == "unit_not_found"
    argv = [part for measure in RED_MEASURES for part in ("--measure", measure)]
    assert_blank_actor(seeded, "component-qc", "sample", "--id", "QC-9",
                       "--unit", "RC-1", *argv)


def test_sample_is_mutation_summary_is_read() -> None:
    assert is_mutation(["sample"], "component-qc")
    assert not is_mutation(["summary"], "component-qc")
    assert not is_mutation(["sample"], "audit")
