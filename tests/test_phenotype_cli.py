"""CLI outcome tests for donor phenotyping commands."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text


def record(db: Path, expect: int = 0, *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "phenotype", "record", "D-1",
                    "--tested-at", "2026-12-20T09:30", *extra)


def test_record_and_show_phenotype(db_with_donor: Path) -> None:
    payload = record(db_with_donor, 0, "--negative", "Fya", "--negative", "Fyb",
                     "--positive", "K", "--method", "genotype", "--notes", "panel A")
    phenotype = payload["phenotype"]
    assert isinstance(phenotype, dict)
    assert phenotype["negative_antigens"] == ["Fya", "Fyb"]
    assert phenotype["method"] == "genotype" and phenotype["bombay"] is False
    assert phenotype["rare"] == {"is_rare": True, "reasons": ["fy_a_b_negative"],
                                 "labels": ["Fy(a-b-)"]}
    completeness = phenotype["completeness"]
    assert isinstance(completeness, dict)
    assert (completeness["typed"], completeness["total"]) == (3, 16)
    shown = cli_json(db_with_donor, 0, "phenotype", "show", "D-1")
    assert shown == payload
    text = cli_text(db_with_donor, 0, "phenotype", "show", "D-1")
    assert "D-1\tnegative Fya,Fyb\tpositive K\tgenotype\ttyped 3/16" in text
    assert "rare Fy(a-b-)" in text


def test_record_bombay_marker(db_with_donor: Path) -> None:
    phenotype = record(db_with_donor, 0, "--bombay")["phenotype"]
    assert isinstance(phenotype, dict)
    assert phenotype["bombay"] is True
    assert phenotype["rare"] == {"is_rare": True, "reasons": ["bombay"],
                                 "labels": ["Bombay (Oh)"]}
    assert "Bombay" in cli_text(db_with_donor, 0, "phenotype", "show", "D-1")


def test_record_and_show_error_codes(db_with_donor: Path) -> None:
    assert cli_json(db_with_donor, 1, "phenotype", "show", "D-1")["error"] == \
        "phenotype_not_found"
    assert cli_json(db_with_donor, 1, "phenotype", "show", "D-404")["error"] == \
        "donor_not_found"
    assert record(db_with_donor, 2, "--negative", "Kell")["error"] == "unknown_antigen"
    assert record(db_with_donor, 2)["error"] == "phenotype_without_results"
    assert record(db_with_donor, 2, "--negative", "K", "--positive", "K")["error"] == \
        "antigen_result_conflict"
    assert record(db_with_donor, 2, "--negative", "K", "--method", "pcr")["error"] == \
        "unknown_phenotype_method"
    no_actor = cli_json(db_with_donor, 2, "phenotype", "record", "D-1", "--negative", "K")
    assert no_actor["error"] == "blank_actor"


def test_correction_via_cli_needs_reason(db_with_donor: Path) -> None:
    record(db_with_donor, 0, "--negative", "K", "--positive", "E")
    refused_payload = record(db_with_donor, 1, "--positive", "K", "--positive", "E")
    assert refused_payload["error"] == "correction_reason_required"
    corrected = record(db_with_donor, 0, "--positive", "K", "--positive", "E",
                       "--correction-reason", "repeat serology")
    phenotype = corrected["phenotype"]
    assert isinstance(phenotype, dict) and phenotype["negative_antigens"] == []
