"""CLI outcome tests for donor phenotyping commands."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, register_donor


def record(db: Path, expect: int = 0, *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "phenotype", "record", "D-1",
                    "--tested-at", "2026-12-20T09:30", *extra)


def phenotype_of(payload: dict[str, object]) -> dict[str, object]:
    phenotype = payload["phenotype"]
    assert isinstance(phenotype, dict)
    return phenotype


def test_record_and_show_phenotype(db_with_donor: Path) -> None:
    payload = record(db_with_donor, 0, "--negative", "Fya", "--negative", "Fyb",
                     "--positive", "K", "--method", "genotype", "--notes", "panel A")
    phenotype = phenotype_of(payload)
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
    phenotype = phenotype_of(record(db_with_donor, 0, "--bombay"))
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
    assert phenotype_of(corrected)["negative_antigens"] == []



def seed_cli_registry(db: Path) -> None:
    assert register_donor(db, "D-2", "A+")[0] == 0
    assert register_donor(db, "D-3", "O+")[0] == 0
    panels = {"D-1": ("--negative", "Fya", "--negative", "Fyb"),
              "D-2": ("--negative", "K", "--negative", "c", "--positive", "E"),
              "D-3": ("--negative", "K", "--positive", "c", "--positive", "E")}
    for donor_id, flags in panels.items():
        cli_json(db, 0, "--actor", ACTOR, "phenotype", "record", donor_id,
                 "--tested-at", "2026-12-20T09:30", *flags)


def entry_ids(payload: dict[str, object], key: str) -> list[object]:
    entries = payload[key]
    assert isinstance(entries, list)
    return [entry["donor_id"] for entry in entries if isinstance(entry, dict)]


def test_rare_donors_listing_and_filters(db_with_donor: Path) -> None:
    seed_cli_registry(db_with_donor)
    payload = cli_json(db_with_donor, 0, "phenotype", "rare-donors", "--on", "2026-12-24")
    assert payload["count"] == 2
    assert entry_ids(payload, "rare_donors") == ["D-1", "D-2"]
    entries = payload["rare_donors"]
    assert isinstance(entries, list) and isinstance(entries[0], dict)
    assert entries[0]["blood_group"] == "O-" and entries[0]["active"] is True
    filtered = cli_json(db_with_donor, 0, "phenotype", "rare-donors", "--antigen", "K")
    assert entry_ids(filtered, "rare_donors") == ["D-2"]
    by_group = cli_json(db_with_donor, 0, "phenotype", "rare-donors", "--blood-group", "O-")
    assert entry_ids(by_group, "rare_donors") == ["D-1"]
    empty = cli_json(db_with_donor, 0, "phenotype", "rare-donors", "--antigen", "Jka")
    assert empty == {"rare_donors": [], "count": 0}
    text = cli_text(db_with_donor, 0, "phenotype", "rare-donors", "--on", "2026-12-24")
    assert "D-1\tO-\tactive\tnegative Fya,Fyb\tFy(a-b-)" in text
    assert "no rare donors" in cli_text(db_with_donor, 0, "phenotype", "rare-donors",
                                        "--antigen", "Jka")


def test_match_outcomes_and_exit_codes(db_with_donor: Path) -> None:
    seed_cli_registry(db_with_donor)
    payload = cli_json(db_with_donor, 0, "phenotype", "match", "--antigen", "K",
                       "--on", "2026-12-24")
    assert entry_ids(payload, "donors") == ["D-2", "D-3"]
    assert payload["required_antigens"] == ["K"] and payload["count"] == 2
    compatible = cli_json(db_with_donor, 0, "phenotype", "match", "--antigen", "Fya",
                          "--blood-group", "B+", "--on", "2026-12-24")
    assert entry_ids(compatible, "donors") == ["D-1"]
    none = cli_json(db_with_donor, 1, "phenotype", "match", "--antigen", "Jka",
                    "--on", "2026-12-24")
    assert none["donors"] == [] and none["count"] == 0
    assert "no matching donors" in cli_text(db_with_donor, 1, "phenotype", "match",
                                            "--antigen", "Jka")
    incompatible = cli_json(db_with_donor, 1, "phenotype", "match", "--antigen", "K",
                            "--blood-group", "B-", "--on", "2026-12-24")
    assert incompatible["count"] == 0 and incompatible["blood_group"] == "B-"
    assert cli_json(db_with_donor, 2, "phenotype", "match")["error"] == \
        "match_without_requirements"
    assert cli_json(db_with_donor, 2, "phenotype", "match", "--antigen", "Kell")["error"] == \
        "unknown_antigen"
    assert cli_json(db_with_donor, 2, "phenotype", "match", "--antigen", "K",
                    "--blood-group", "X+")["error"] == "unknown_blood_group"
    assert cli_json(db_with_donor, 2, "phenotype", "coverage",
                    "--on", "24-12-2026")["error"] == "bad_date"


def test_coverage_command(db_with_donor: Path) -> None:
    seed_cli_registry(db_with_donor)
    payload = cli_json(db_with_donor, 0, "phenotype", "coverage", "--on", "2026-12-24")
    assert (payload["active_donors"], payload["typed_donors"], payload["rare_donors"],
            payload["percent_typed"]) == (3, 3, 2, 100.0)
    by_antigen = payload["by_antigen"]
    assert isinstance(by_antigen, list) and len(by_antigen) == 16
    kell = next(item for item in by_antigen if isinstance(item, dict)
                and item["antigen"] == "K")
    assert (kell["typed_donors"], kell["negative_donors"]) == (2, 2)
    text = cli_text(db_with_donor, 0, "phenotype", "coverage", "--on", "2026-12-24")
    assert text.startswith("typed 3/3 active donors (100.0%), 2 rare")
    assert "K\ttyped 2\tnegative 2" in text
