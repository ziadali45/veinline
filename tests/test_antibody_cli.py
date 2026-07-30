"""Antibody CLI: open/cell/analyse/conclude/history exits and payloads."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from test_antibody_domain import anti_k_panel
from veinline.roles import is_mutation

AT = "2027-01-10T09:00"


def open_case(db: Path, case_id: str = "AB-1", screen: str = "positive",
              expect: int = 0) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "antibody", "open", case_id,
                    "--ref", "PAT-9", "--sample", f"SMP-{case_id}",
                    "--screen", screen, "--at", AT)


def record_panel(db: Path) -> None:
    for panel_cell in anti_k_panel():
        cli_json(db, 0, "--actor", ACTOR, "antibody", "cell", "AB-1",
                 panel_cell.cell_id,
                 "--homozygous", ",".join(panel_cell.homozygous_antigens),
                 "--heterozygous", ",".join(panel_cell.heterozygous_antigens),
                 "--grade", str(panel_cell.grade), "--at", AT)


def test_open_panel_analyse_conclude_history_flow(db: Path) -> None:
    payload = open_case(db)
    case = payload["case"]
    assert isinstance(case, dict) and case["status"] == "open"
    # Nothing identified yet on an empty panel: exit 1, not an error.
    cli_json(db, 1, "antibody", "analyse", "AB-1")
    record_panel(db)
    analysis = cli_json(db, 0, "antibody", "analyse", "AB-1")
    assert analysis["identified"] == ["anti-K"]
    assert analysis["candidates"] == ["K", "Jka"]
    assert "E" in analysis["ruled_out"]  # type: ignore[operator]
    assert "Jka" in analysis["unexcluded"]  # type: ignore[operator]
    evidence = analysis["evidence"]
    assert isinstance(evidence, list)
    kell = next(item for item in evidence
                if isinstance(item, dict) and item["antigen"] == "K")
    assert kell["verdict"] == "identified"
    p_value = kell["p_value"]
    assert isinstance(p_value, dict) and p_value["fraction"] == "1/165"
    concluded = cli_json(db, 0, "--actor", ACTOR, "antibody", "conclude",
                         "AB-1", "--specificities", "K", "--at", AT)
    assert concluded["antigen_negative_required"] == ["K"]
    # History stands, so the history verdict exits 1.
    history = cli_json(db, 1, "antibody", "history", "--ref", "PAT-9")
    assert history["antigen_negative_required"] == ["K"]
    text = cli_text(db, 1, "antibody", "history", "--ref", "PAT-9")
    assert "anti-K" in text
    cli_json(db, 0, "--actor", ACTOR, "antibody", "close", "AB-1",
             "--at", AT)
    listing = cli_text(db, 0, "antibody", "list", "--patient", "PAT-9",
                       "--status", "closed")
    assert "AB-1\tPAT-9" in listing


def test_history_survives_later_negative_screen(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "antibody", "history-record",
             "HIST-EXT-1", "--ref", "PAT-9", "--specificity", "Jka",
             "--first-identified", "2019-06-01", "--at", AT)
    open_case(db, "AB-2", screen="negative")
    history = cli_json(db, 1, "antibody", "history", "--ref", "PAT-9")
    assert history["antigen_negative_required"] == ["Jka"]
    empty = cli_json(db, 0, "antibody", "history", "--ref", "PAT-404")
    assert empty["history"] == []
    assert "no historical antibodies" in cli_text(
        db, 0, "antibody", "history", "--ref", "PAT-404")


def test_status_verbs_and_bad_input(db: Path) -> None:
    open_case(db)
    cli_json(db, 0, "--actor", ACTOR, "antibody", "cell", "AB-1", "1",
             "--homozygous", "K", "--grade", "2", "--enzyme-grade", "3",
             "--at", AT)
    for verb in ("inconclusive", "resume"):
        payload = cli_json(db, 0, "--actor", ACTOR, "antibody", verb,
                           "AB-1", "--at", AT)
        assert isinstance(payload["case"], dict)
    refused = cli_json(db, 2, "--actor", ACTOR, "antibody", "cell", "AB-1",
                       "2", "--homozygous", "Zz", "--grade", "1",
                       "--at", AT)
    assert refused["error"] == "unknown_antigen"
    refused = cli_json(db, 2, "--actor", ACTOR, "antibody", "cell", "AB-1",
                       "2", "--homozygous", "K", "--grade", "9", "--at", AT)
    assert refused["error"] == "antibody_grade_out_of_range"
    refused = cli_json(db, 1, "antibody", "analyse", "AB-404")
    assert refused["error"] == "antibody_case_not_found"
    cli_json(db, 0, "--actor", ACTOR, "antibody", "cancel", "AB-1",
             "--at", AT)


def test_role_verbs_and_blank_actor(db: Path) -> None:
    for verb in ("open", "cell", "conclude", "inconclusive", "resume",
                 "close", "cancel", "history-record"):
        assert is_mutation([verb], "antibody"), verb
    for verb in ("analyse", "history", "list"):
        assert not is_mutation([verb], "antibody"), verb
    assert_blank_actor(db, "antibody", "open", "AB-1", "--ref", "PAT-9",
                       "--sample", "SMP-1", "--screen", "positive",
                       "--at", AT)
