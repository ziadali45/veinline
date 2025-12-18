"""Audit dataset CLI: exit 0 complete, 1 incomplete/outlier, 2 unusable."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline import audit_dataset as ad
from veinline.roles import is_mutation

FIELDS = [f"--field={name}=110" for name in ad.FIELD_WEIGHTS]


def submit_args(submission_id: str, site: str, numerator: int,
                fields: list[str] | None = None) -> list[str]:
    return ["--actor", ACTOR, "audit-dataset", "submit", "--id", submission_id,
            "--site", site, "--period-start", "2026-01-01", "--period-end", "2026-03-31",
            "--indicator", "appropriate_red_cell", "--eligible", "110", "--excluded", "10",
            "--denominator", "100", "--numerator", str(numerator),
            "--submitted-at", "2026-04-15T09:00", *(fields or FIELDS)]


def test_submit_validate_benchmark_and_list(db: Path) -> None:
    payload = cli_json(db, 0, *submit_args("SUB-1", "SITE-A", 80))
    assert payload["validation"]["complete"] is True  # type: ignore[index]
    assert payload["validation"]["completeness"]["fraction"] == "1"  # type: ignore[index]
    cli_json(db, 0, *submit_args("SUB-2", "SITE-B", 60))
    cli_json(db, 0, *submit_args("SUB-3", "SITE-C", 90))
    validated = cli_json(db, 0, "audit-dataset", "validate", "SUB-1")
    assert validated["validation"]["issues"] == []  # type: ignore[index]
    bench = cli_json(db, 0, "audit-dataset", "benchmark", "SUB-1")
    assert bench["rate"]["fraction"] == "4/5"  # type: ignore[index]
    assert bench["pooled_rate"]["fraction"] == "23/30"  # type: ignore[index]
    assert bench["percentile"]["fraction"] == "1/2" and bench["rank"] == 2
    assert bench["flag"] == "within" and bench["needs_attention"] is False
    assert "SITE-A" in cli_text(db, 0, "audit-dataset", "benchmark", "SUB-1")
    listed = cli_json(db, 0, "audit-dataset", "list", "--site", "SITE-B")
    assert listed["count"] == 1
    assert "SUB-2" in cli_text(db, 0, "audit-dataset", "list")


def test_incomplete_submit_and_outlier_benchmark_exit_1(db: Path) -> None:
    thin = [f"--field={name}={0 if name == 'indication' else 110}"
            for name in ad.FIELD_WEIGHTS]
    payload = cli_json(db, 1, *submit_args("SUB-1", "SITE-A", 10, thin))
    assert payload["validation"]["issues"] == ["completeness_below_threshold"]  # type: ignore[index]
    assert payload["validation"]["missing_fields"] == ["indication"]  # type: ignore[index]
    cli_json(db, 1, "audit-dataset", "validate", "SUB-1")
    cli_json(db, 0, *submit_args("SUB-2", "SITE-B", 80))
    cli_json(db, 0, *submit_args("SUB-3", "SITE-C", 85))
    bench = cli_json(db, 1, "audit-dataset", "benchmark", "SUB-1")
    assert bench["flag"] == "outlier" and bench["adverse"] is True
    assert bench["excluded_peers"] == 0 and bench["peers"] == 3


def test_unusable_input_exits_2_and_read_verbs(db: Path) -> None:
    assert_blank_actor(db, *submit_args("SUB-1", "SITE-A", 80)[2:])
    bad = submit_args("SUB-1", "SITE-A", 101)
    assert cli_json(db, 2, *bad)["error"] == "audit_dataset_numerator_above_denominator"
    malformed = submit_args("SUB-1", "SITE-A", 80, ["--field=indication"])
    assert cli_json(db, 2, *malformed)["error"] == "bad_field_count"
    assert cli_json(db, 1, "audit-dataset", "validate", "SUB-404")["error"] == (
        "audit_dataset_submission_not_found")
    for verb in ("validate", "benchmark", "list"):
        assert not is_mutation([verb], "audit-dataset"), verb
    assert is_mutation(["submit"], "audit-dataset")
