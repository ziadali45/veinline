"""HLA platelet CLI: exit codes, exact payloads, ranked donors."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, register_donor, run_cli

AT = "2026-12-24T09:30"


def type_patient(db: Path) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, "hla", "type", "--patient", "P-1",
                    "--a", "02:01,03:01", "--b", "07:02,44:02", "--at", AT)


def type_donor(db: Path, donor_id: str, a: str = "02:01,03:01",
               b: str = "07:02,44:02") -> None:
    code, text = register_donor(db, donor_id)
    assert code == 0, text
    cli_json(db, 0, "--actor", ACTOR, "hla", "type", "--donor", donor_id,
             "--a", a, "--b", b, "--at", AT)


def test_type_patient_and_donor_payloads(db: Path) -> None:
    payload = type_patient(db)
    typing = payload["typing"]
    assert isinstance(typing, dict)
    assert typing["patient_ref"] == "P-1"
    assert typing["antigens"] == ["A2", "A3", "B7", "B44"]
    type_donor(db, "D-1")
    text = cli_text(db, 0, "--actor", ACTOR, "hla", "type", "--patient", "P-2",
                    "--a", "01:01,02:01", "--b", "08:01,44:02", "--at", AT)
    assert "P-2\tA A*01:01/A*02:01 B B*08:01/B*44:02" in text


def test_type_needs_exactly_one_subject(db: Path) -> None:
    neither = cli_json(db, 2, "--actor", ACTOR, "hla", "type",
                       "--a", "02:01,03:01", "--b", "07:02,44:02")
    assert neither["error"] == "hla_typing_subject"
    both = cli_json(db, 2, "--actor", ACTOR, "hla", "type", "--patient", "P-1",
                    "--donor", "D-1", "--a", "02:01,03:01", "--b", "07:02,44:02")
    assert both["error"] == "hla_typing_subject"
    off_panel = cli_json(db, 2, "--actor", ACTOR, "hla", "type", "--patient", "P-1",
                         "--a", "99:01,03:01", "--b", "07:02,44:02")
    assert off_panel["error"] == "unknown_hla_allele"


def test_antibody_panel_exact_pra_payload(db: Path) -> None:
    type_patient(db)
    payload = cli_json(db, 0, "--actor", ACTOR, "hla", "antibody", "P-1", "--id", "AB-1",
                       "--specificities", "A11,B35", "--reactive", "1",
                       "--panel-total", "3", "--at", AT)
    panel = payload["panel"]
    assert isinstance(panel, dict)
    assert panel["pra_percent"] == {"fraction": "100/3", "numerator": 100,
                                    "denominator": 3, "decimal": "33.333333"}
    assert panel["sensitisation"] == "sensitised"
    assert panel["specificities"] == ["A11", "B35"]
    self_target = cli_json(db, 2, "--actor", ACTOR, "hla", "antibody", "P-1", "--id", "AB-2",
                           "--specificities", "A2", "--reactive", "10",
                           "--panel-total", "100", "--at", AT)
    assert self_target["error"] == "antibody_against_self"


def cci(db: Path, episode_id: str, expect: int, *, pre: str = "10", post: str = "15",
        timing: str = "one_hour", at: str = AT) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "hla", "cci", "P-1", "--id", episode_id,
                    "--timing", timing, "--pre", pre, "--post", post,
                    "--bsa", "1.8", "--dose", "3", "--at", at)


def test_cci_exact_payload_and_refractory_exit_one(db: Path) -> None:
    first = cci(db, "CCI-1", 0)  # poor, but one episode is not refractory
    episode = first["episode"]
    assert isinstance(episode, dict)
    assert episode["cci"] == {"fraction": "3000", "numerator": 3000,
                              "denominator": 1, "decimal": "3000"}
    assert episode["poor"] is True
    second = cci(db, "CCI-2", 1, at="2026-12-25T09:30")  # refractory: payload, exit 1
    summary = second["summary"]
    assert isinstance(summary, dict)
    assessment = summary["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["status"] == "refractory"
    assert assessment["refractory"] is True
    assert assessment["consecutive_poor_one_hour"] == 2
    # An adequate recovery exits 0 again.
    recovered = cci(db, "CCI-3", 0, post="40", at="2026-12-26T09:30")
    assert isinstance(recovered["episode"], dict)
    assert recovered["episode"]["poor"] is False
    bad = cli_json(db, 2, "--actor", ACTOR, "hla", "cci", "P-1", "--id", "CCI-4",
                   "--timing", "one_hour", "--pre", "ten", "--post", "15",
                   "--bsa", "1.8", "--dose", "3", "--at", AT)
    assert "error" in bad


def test_match_ranks_and_exits_one_without_selectable_donor(db: Path) -> None:
    untyped = cli_json(db, 1, "hla", "match", "P-1")
    assert untyped["reason_codes"] == ["patient_not_typed"]
    assert untyped["ranked"] == []
    type_patient(db)
    no_donors = cli_json(db, 1, "hla", "match", "P-1")
    assert no_donors["reason_codes"] == ["no_selectable_donor"]
    cli_json(db, 0, "--actor", ACTOR, "hla", "antibody", "P-1", "--id", "AB-1",
             "--specificities", "A11", "--reactive", "40", "--panel-total", "100",
             "--at", AT)
    type_donor(db, "D-TARGETED", a="02:01,11:01")
    type_donor(db, "D-BX", a="02:01,26:01")
    type_donor(db, "D-EXACT")
    payload = cli_json(db, 0, "hla", "match", "P-1",
                       "--crossmatch-compatible", "D-BX")
    ranked = payload["ranked"]
    assert isinstance(ranked, list)
    assert [(entry["donor_id"], entry["grade"]) for entry in ranked] == [
        ("D-EXACT", "A"), ("D-BX", "BX")]
    excluded = payload["excluded"]
    assert isinstance(excluded, list)
    assert excluded[0]["donor_id"] == "D-TARGETED"
    assert excluded[0]["reason_codes"] == ["antibody_targeted_antigen"]
    assert payload["count"] == 2
    text = cli_text(db, 0, "hla", "match", "P-1")
    assert "D-EXACT\tgrade A" in text
    assert "excluded:" in text
    conflict = cli_json(db, 2, "hla", "match", "P-1",
                        "--crossmatch-compatible", "D-BX",
                        "--crossmatch-incompatible", "D-BX")
    assert conflict["error"] == "conflicting_crossmatch_result"
    limited = cli_json(db, 0, "hla", "match", "P-1", "--limit", "1")
    assert isinstance(limited["ranked"], list) and len(limited["ranked"]) == 1
    assert limited["count"] == 2


def test_mutations_need_actor_but_match_is_a_read(db: Path) -> None:
    code, text = run_cli(db, "hla", "type", "--patient", "P-1",
                         "--a", "02:01,03:01", "--b", "07:02,44:02")
    assert code == 2
    assert "blank_actor" in text
    code, _ = run_cli(db, "hla", "match", "P-1")
    assert code == 1  # untyped payload, not a permission refusal
