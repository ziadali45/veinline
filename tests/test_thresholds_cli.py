"""Threshold CLI: exit 0/1 inappropriate payload/2, roles, summary."""

from __future__ import annotations

from pathlib import Path

from conftest import assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

RBC = ("thresholds", "assess", "--patient", "PAT-1", "--component-type", "red_cells",
       "--context", "stable_restrictive")


def test_assess_exit_codes_and_exact_payload(db: Path) -> None:
    payload = cli_json(db, 0, *RBC, "--hb-g-l", "65", "--units", "1")
    assert payload["classification"] == "appropriate"
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["threshold"] == {"fraction": "70", "numerator": 70,
                                       "denominator": 1, "decimal": "70"}
    assert assessment["margin"]["decimal"] == "5"  # type: ignore[index]
    assert assessment["recommended_units_now"] == 1
    assert assessment["reason_codes"] == ["standing_indicated", "indicated_and_given",
                                          "single_unit"]
    # Assess records nothing: the summary stays empty.
    assert cli_json(db, 0, "thresholds", "summary")["total"] == 0
    inappropriate = cli_json(db, 1, *RBC, "--hb-g-l", "95", "--units", "1")
    assert inappropriate["classification"] == "inappropriate"
    assert inappropriate["inappropriate"] is True
    borderline = cli_json(db, 0, *RBC, "--hb-g-l", "70", "--units", "0")
    assert borderline["classification"] == "borderline"
    acs = cli_json(db, 0, "thresholds", "assess", "--patient", "PAT-1",
                   "--component-type", "red_cells", "--context", "acute_coronary_syndrome",
                   "--hb-g-l", "85", "--units", "1", "--override-reason", "cardiac_ischaemia",
                   "--override-justification", "ongoing chest pain with ECG changes")
    assert acs["classification"] == "appropriate_with_override"
    text = cli_text(db, 1, *RBC, "--hb-g-l", "60", "--units", "2")
    assert "inappropriate" in text and "reassess haemoglobin and symptoms 15-240 min" in text


def test_assess_unusable_input_exits_2(db: Path) -> None:
    missing = cli_json(db, 2, *RBC, "--units", "1")
    assert missing["error"] == "missing_hb_g_l"
    mismatch = cli_json(db, 2, "thresholds", "assess", "--patient", "PAT-1",
                        "--component-type", "platelets", "--context", "stable_restrictive",
                        "--platelet-count", "5", "--units", "1")
    assert mismatch["error"] == "context_component_mismatch"
    unknown = cli_json(db, 2, *RBC, "--hb-g-l", "65", "--units", "1",
                       "--override-reason", "because")
    assert unknown["error"] == "unknown_override_reason"
    short = cli_json(db, 2, *RBC, "--hb-g-l", "85", "--units", "1",
                     "--override-reason", "symptomatic", "--override-justification", "tired")
    assert short["error"] == "override_justification_required"
    bad_inr = cli_json(db, 2, "thresholds", "assess", "--patient", "PAT-1",
                       "--component-type", "plasma", "--context", "plasma_active_bleeding",
                       "--inr", "high", "--weight-kg", "70", "--units", "4")
    assert bad_inr["error"] == "bad_inr"


def test_record_summary_and_filters(db: Path) -> None:
    record = ("--actor", "nurse-1", "thresholds", "record", "--id", "TH-1",
              "--patient", "PAT-1", "--component-type", "platelets",
              "--context", "major_surgery", "--platelet-count", "42", "--units", "1",
              "--at", "2026-12-25T09:00")
    payload = cli_json(db, 0, *record)
    assert payload["classification"] == "appropriate"
    decision = payload["decision"]
    assert isinstance(decision, dict) and decision["recorded_by"] == "nurse-1"
    duplicate = cli_json(db, 1, *record)
    assert duplicate["error"] == "duplicate_threshold_decision"
    inappropriate = cli_json(
        db, 1, "--actor", "nurse-1", "thresholds", "record", "--id", "TH-2",
        "--patient", "PAT-1", "--component-type", "plasma",
        "--context", "plasma_volume_expansion", "--inr", "1.1", "--weight-kg", "70",
        "--units", "2", "--at", "2026-12-25T10:00")
    assert inappropriate["classification"] == "inappropriate"
    one = cli_json(db, 0, "thresholds", "summary", "TH-1")
    assert one["classification"] == "appropriate"
    assert cli_json(db, 1, "thresholds", "summary", "TH-2")["inappropriate"] is True
    missing = cli_json(db, 1, "thresholds", "summary", "TH-9")
    assert missing["error"] == "threshold_decision_not_found"
    summary = cli_json(db, 1, "thresholds", "summary")
    assert (summary["total"], summary["appropriate"], summary["inappropriate"]) == (2, 1, 1)
    assert summary["inappropriate_rate"]["fraction"] == "1/2"  # type: ignore[index]
    filtered = cli_json(db, 0, "thresholds", "summary", "--component-type", "platelets")
    assert filtered["total"] == 1
    by_class = cli_json(db, 1, "thresholds", "summary", "--classification", "inappropriate")
    assert by_class["total"] == 1 and by_class["count"] == 1
    assert "2 decision(s)" in cli_text(db, 1, "thresholds", "summary")
    assert_blank_actor(db, "thresholds", "record", "--id", "TH-3", "--patient", "PAT-1",
                       "--component-type", "red_cells", "--context", "stable_restrictive",
                       "--hb-g-l", "65", "--units", "1")


def test_threshold_verbs_role_enforcement(db: Path) -> None:
    assert not is_mutation(["assess"], "thresholds")
    assert not is_mutation(["summary"], "thresholds")
    assert is_mutation(["record"], "thresholds")
    # Other areas' assess spellings keep their own meaning.
    assert is_mutation(["assess"], "shortage")
    assert not is_mutation(["assess"], "mtp")
    for name, role in (("admin-1", "admin"), ("auditor-1", "viewer")):
        cli_json(db, 0, "--actor", "admin-1", "operator", "add",
                 "--actor-name", name, "--role", role)
    # A viewer may assess and summarise, but not record.
    assert cli_json(db, 0, "--actor", "auditor-1", *RBC,
                    "--hb-g-l", "65", "--units", "1")["classification"] == "appropriate"
    denied = cli_json(db, 1, "--actor", "auditor-1", "thresholds", "record",
                      "--id", "TH-1", "--patient", "PAT-1", "--component-type", "red_cells",
                      "--context", "stable_restrictive", "--hb-g-l", "65", "--units", "1")
    assert denied["error"] == "permission_denied"
