"""Pathogen CLI: treat/check/summary payloads and exit codes."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import cast

from conftest import ACTOR, cli_json, cli_text, run_cli, seed_donation, seed_unit
from pathogen_helpers import COLLECTED_AT
from veinline.store import Store

TREAT_AT = "2026-12-21T09:30"
CHECK_AT = "2026-12-21T11:00"


def seed_units(db: Path) -> Path:
    with Store(db) as store:
        seed_donation(store)
        seed_unit(store, "DON-1-PLT1", "DON-1", component_type="platelets", volume_ml=300,
                  collected_at=COLLECTED_AT, expires_at=COLLECTED_AT + timedelta(days=7))
        seed_unit(store, "DON-1-PLS1", "DON-1", component_type="plasma", volume_ml=280,
                  collected_at=COLLECTED_AT, expires_at=COLLECTED_AT + timedelta(days=365))
    return db


def treat_platelets(db: Path) -> dict[str, object]:
    return cli_json(db, 0, "--actor", ACTOR, "pathogen", "treat", "DON-1-PLT1", "--id", "PRT-1",
                    "--method", "amotosalen_uva", "--illumination-minutes", "4.5",
                    "--at", TREAT_AT)


def nested(payload: dict[str, object], key: str) -> dict[str, object]:
    return cast("dict[str, object]", payload[key])


def test_treat_payload_is_exact(db: Path) -> None:
    payload = treat_platelets(seed_units(db))
    treatment = nested(payload, "treatment")
    assert nested(treatment, "dose_umol") == {"fraction": "45", "numerator": 45,
                                               "denominator": 1, "decimal": "45"}
    assert nested(treatment, "illumination_minutes")["fraction"] == "9/2"
    efficacy = nested(treatment, "efficacy")
    enveloped = nested(efficacy, "enveloped_virus")
    assert nested(enveloped, "log_reduction")["fraction"] == "6"
    assert nested(enveloped, "survival_fraction")["fraction"] == "1/1000000"
    assert treatment["expiry_after"] == "2026-12-26T09:30:00+00:00"
    assert payload["expires_at"] == "2026-12-26T09:30:00+00:00"
    assert payload["applicable_methods"] == ["amotosalen_uva", "riboflavin_uv"]
    assert nested(payload, "release") == {"eligible": False,
                                           "reason_codes": ["quality_check_missing"]}
    assert payload["latest_check"] is None and payload["verdict"] is None


def test_check_untreated_is_ineligible_payload(db: Path) -> None:
    payload = cli_json(seed_units(db), 1, "--actor", ACTOR, "pathogen", "check", "DON-1-PLT1",
                       "--id", "QC-1", "--pre-platelet-yield", "320",
                       "--post-platelet-yield", "288", "--at", CHECK_AT)
    assert payload["treatment"] is None
    assert nested(payload, "release")["reason_codes"] == ["no_treatment"]
    text = cli_text(db, 1, "pathogen", "summary", "--unit", "DON-1-PLT1", "--at", CHECK_AT)
    assert "untreated" in text and "no_treatment" in text


def test_check_failed_then_passing(db: Path) -> None:
    seed_units(db)
    treat_platelets(db)
    failed = cli_json(db, 1, "--actor", ACTOR, "pathogen", "check", "DON-1-PLT1", "--id", "QC-1",
                      "--pre-platelet-yield", "320", "--post-platelet-yield", "200",
                      "--at", CHECK_AT)
    assert nested(failed, "verdict") == {
        "passed": False,
        "reason_codes": ["platelet_yield_loss_excessive", "platelet_yield_below_minimum"]}
    assert nested(nested(failed, "latest_check"), "yield_loss_percent")["fraction"] == "75/2"
    passed = cli_json(db, 0, "--actor", ACTOR, "pathogen", "check", "DON-1-PLT1", "--id", "QC-2",
                      "--pre-platelet-yield", "320", "--post-platelet-yield", "288",
                      "--at", "2026-12-21T12:00")
    assert nested(passed, "release") == {"eligible": True, "reason_codes": []}
    text = cli_text(db, 0, "pathogen", "summary", "--unit", "DON-1-PLT1",
                    "--at", "2026-12-21T12:00")
    assert "quality passed" in text and "release eligible" in text


def test_summary_aggregate_and_filters(db: Path) -> None:
    seed_units(db)
    treat_platelets(db)
    cli_json(db, 0, "--actor", ACTOR, "pathogen", "treat", "DON-1-PLS1", "--id", "PRT-2",
             "--method", "methylene_blue", "--illumination-minutes", "20", "--at", TREAT_AT)
    cli_json(db, 0, "--actor", ACTOR, "pathogen", "check", "DON-1-PLT1", "--id", "QC-1",
             "--pre-platelet-yield", "320", "--post-platelet-yield", "288",
             "--haemolysis-percent", "0.5", "--at", CHECK_AT)
    payload = cli_json(db, 0, "pathogen", "summary", "--at", CHECK_AT)
    summary = nested(payload, "summary")
    assert summary["total_treatments"] == 2
    assert summary["by_method"] == {"amotosalen_uva": 1, "methylene_blue": 1}
    assert summary["by_component"] == {"platelets": 1, "plasma": 1}
    assert nested(summary, "mean_yield_loss_percent")["fraction"] == "10"
    assert nested(summary, "max_haemolysis_percent")["fraction"] == "1/2"
    assert summary["expiry_capped"] == 2 and summary["releasable"] == 1
    plasma = cli_json(db, 0, "pathogen", "summary", "--component-type", "plasma",
                      "--at", CHECK_AT)
    assert nested(plasma, "summary")["total_treatments"] == 1
    assert nested(plasma, "summary")["mean_yield_loss_percent"] is None
    text = cli_text(db, 0, "pathogen", "summary", "--method", "amotosalen_uva", "--at", CHECK_AT)
    assert text.startswith("treatments 1\tchecks 1 (1 passed")


def test_invalid_input_exits_two(db: Path) -> None:
    seed_units(db)
    code, text = run_cli(db, "--json", "--actor", ACTOR, "pathogen", "treat", "DON-1-PLT1",
                         "--id", "PRT-1", "--method", "gamma", "--illumination-minutes", "4",
                         "--at", TREAT_AT)
    assert code == 2 and "unknown_method" in text
    code, text = run_cli(db, "--json", "--actor", ACTOR, "pathogen", "treat", "DON-1-PLT1",
                         "--id", "PRT-1", "--method", "amotosalen_uva",
                         "--illumination-minutes", "soon", "--at", TREAT_AT)
    assert code == 2 and "invalid_illumination_minutes" in text
    code, text = run_cli(db, "--json", "--actor", ACTOR, "pathogen", "treat", "DON-1-PLT1",
                         "--id", "PRT-1", "--method", "amotosalen_uva",
                         "--illumination-minutes", "30", "--at", TREAT_AT)
    assert code == 2 and "illumination_out_of_range" in text
    code, text = run_cli(db, "--json", "pathogen", "summary", "--component-type", "soup")
    assert code == 2 and "unknown_component_type" in text
    treat_platelets(db)
    code, text = run_cli(db, "--json", "--actor", ACTOR, "pathogen", "check", "DON-1-PLT1",
                         "--id", "QC-1", "--haemolysis-percent", "0.5", "--at", CHECK_AT)
    assert code == 2 and "yield_pair_incomplete" in text


def test_state_conflicts_exit_one(db: Path) -> None:
    seed_units(db)
    code, text = run_cli(db, "--json", "--actor", ACTOR, "pathogen", "treat", "DON-1-PLT1",
                         "--id", "PRT-1", "--method", "methylene_blue",
                         "--illumination-minutes", "20", "--at", TREAT_AT)
    assert code == 1 and "method_not_applicable" in text
    code, text = run_cli(db, "--json", "pathogen", "summary", "--unit", "NOPE-1")
    assert code == 1 and "unit_not_found" in text
    code, text = run_cli(db, "--json", "--actor", ACTOR, "pathogen", "treat", "DON-1-PLT1",
                         "--id", "PRT-1", "--method", "amotosalen_uva",
                         "--illumination-minutes", "4", "--at", TREAT_AT)
    assert code == 0, text
    code, text = run_cli(db, "--json", "--actor", ACTOR, "pathogen", "treat", "DON-1-PLT1",
                         "--id", "PRT-2", "--method", "riboflavin_uv",
                         "--illumination-minutes", "10", "--at", TREAT_AT)
    assert code == 1 and "already_treated" in text


def test_viewer_cannot_treat_or_check_but_can_summarise(db: Path) -> None:
    seed_units(db)
    for actor, role in (("admin-1", "admin"), ("auditor-1", "viewer")):
        code, text = run_cli(db, "--actor", "admin-1", "operator", "add", "--actor-name", actor,
                             "--role", role)
        assert code == 0, text
    code, text = run_cli(db, "--json", "--actor", "auditor-1", "pathogen", "treat",
                         "DON-1-PLT1", "--id", "PRT-1", "--method", "amotosalen_uva",
                         "--illumination-minutes", "4", "--at", TREAT_AT)
    assert code == 1 and "permission_denied" in text
    code, text = run_cli(db, "--json", "--actor", "auditor-1", "pathogen", "check",
                         "DON-1-PLT1", "--id", "QC-1", "--pre-platelet-yield", "320",
                         "--post-platelet-yield", "288", "--at", CHECK_AT)
    assert code == 1 and "permission_denied" in text
    payload = cli_json(db, 0, "--actor", "auditor-1", "pathogen", "summary", "--at", CHECK_AT)
    assert nested(payload, "summary")["total_treatments"] == 0
