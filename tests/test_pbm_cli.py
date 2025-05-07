"""PBM CLI: exit 0/1 anaemic-or-non-compliant payload/2 unusable."""

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from veinline.roles import is_mutation


def screen(db: Path, screening_id: str = "SCR-1", patient: str = "PAT-1",
           hb: str = "11.5", expect: int = 1) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "pbm", "screen", "--id", screening_id,
                    "--patient", patient, "--sex", "female", "--procedure",
                    "major_orthopaedic", "--hb", hb, "--ferritin", "20",
                    "--screened-on", "2026-11-01", "--surgery-on", "2026-12-20",
                    "--weight-kg", "70")


def test_full_bundle_flow_exit_codes(db: Path) -> None:
    payload = screen(db)  # anaemic and below the 13 g/dL target: exit 1 with payload
    screening = payload["screening"]
    assert isinstance(screening, dict)
    assert screening["severity"] == "mild" and screening["anaemic"] is True
    assert screening["haemoglobin_g_dl"] == {"fraction": "23/2", "numerator": 23,
                                              "denominator": 2, "decimal": "11.5"}
    recommendation = payload["iron_recommendation"]
    assert isinstance(recommendation, dict) and recommendation["action"] == "oral"
    plan = cli_json(db, 0, "--actor", ACTOR, "pbm", "plan", "--id", "PLAN-1",
                    "--screening", "SCR-1", "--planned-on", "2026-11-02")
    body = plan["plan"]
    assert isinstance(body, dict)
    assert (body["iron_action"], body["iron_dose_mg"]) == ("oral", 65)
    assert (body["txa_decision"], body["txa_dose_mg"]) == ("give", 1000)
    assert body["salvage_planned"] is True
    salvage = cli_json(db, 0, "--actor", ACTOR, "pbm", "salvage", "--id", "SAL-1",
                       "--screening", "SCR-1", "--collected-ml", "800",
                       "--processed-ml", "500", "--returned-ml", "300", "--on", "2026-12-20")
    assert salvage["yield_fraction"]["fraction"] == "3/8"  # type: ignore[index]
    episode = cli_json(db, 0, "--actor", ACTOR, "pbm", "episode", "--id", "EPI-1",
                       "--screening", "SCR-1", "--pre-hb", "6.9", "--units", "1",
                       "--post-hb", "7.5", "--on", "2026-12-21")
    assert episode["compliant"] is True
    compliance = cli_json(db, 0, "pbm", "compliance", "SCR-1")
    bundle = compliance["bundle"]
    assert isinstance(bundle, dict) and bundle["compliant"] is True
    assert bundle["score"]["fraction"] == "1"  # type: ignore[index]
    summary = cli_json(db, 1, "pbm", "summary", "PAT-1")  # anaemic, though compliant
    assert summary["anaemic"] is True and summary["compliant"] is True
    assert cli_json(db, 0, "pbm", "non-compliant")["count"] == 0
    assert "bundle 6/6" in cli_text(db, 0, "pbm", "compliance", "SCR-1")


def test_non_compliant_patient_and_episode_breach(db: Path) -> None:
    screen(db, "SCR-2", "PAT-2", hb="11")
    compliance = cli_json(db, 1, "pbm", "compliance", "SCR-2")
    bundle = compliance["bundle"]
    assert isinstance(bundle, dict) and bundle["score"]["fraction"] == "1/4"  # type: ignore[index]
    assert bundle["missed"] == ["iron_therapy", "tranexamic_acid", "cell_salvage"]
    flagged = cli_json(db, 1, "pbm", "non-compliant")
    assert flagged["count"] == 1
    episode = cli_json(db, 1, "--actor", ACTOR, "pbm", "episode", "--id", "EPI-2",
                       "--screening", "SCR-2", "--pre-hb", "9", "--units", "2",
                       "--on", "2026-12-21")
    assert episode["compliant"] is False
    evaluation = episode["evaluation"]
    assert isinstance(evaluation, dict)
    assert evaluation["reason_codes"] == ["above_restrictive_threshold",
                                          "multiple_units_without_reassessment"]


def test_plan_overrides_and_contraindication(db: Path) -> None:
    screen(db)
    plan = cli_json(db, 0, "--actor", ACTOR, "pbm", "plan", "--id", "PLAN-1",
                    "--screening", "SCR-1", "--planned-on", "2026-11-02",
                    "--iron-action", "intravenous", "--contraindication", "txa_allergy",
                    "--no-salvage-planned")
    body = plan["plan"]
    assert isinstance(body, dict)
    assert (body["iron_action"], body["iron_dose_mg"], body["iron_duration_days"]) == (
        "intravenous", 1000, 1)
    assert (body["txa_decision"], body["txa_dose_mg"]) == ("withhold", 0)
    assert body["txa_contraindications"] == ["txa_allergy"]
    assert body["salvage_planned"] is False
    refused_plan = cli_json(db, 2, "--actor", ACTOR, "pbm", "plan", "--id", "PLAN-2",
                            "--screening", "SCR-1", "--planned-on", "2026-11-03",
                            "--txa-decision", "give", "--contraindication", "txa_allergy")
    assert refused_plan["error"] == "txa_contraindicated"


def test_unusable_input_and_missing_records(db: Path) -> None:
    bad = cli_json(db, 2, "--actor", ACTOR, "pbm", "screen", "--id", "SCR-9",
                   "--patient", "PAT-9", "--sex", "female", "--procedure", "cardiac",
                   "--hb", "120")  # g/L typed as g/dL
    assert bad["error"] == "implausible_haemoglobin"
    missing = cli_json(db, 1, "pbm", "summary", "PAT-404")
    assert missing["error"] == "pbm_patient_not_found"
    no_screening = cli_json(db, 1, "--actor", ACTOR, "pbm", "plan", "--id", "PLAN-9",
                            "--screening", "SCR-404")
    assert no_screening["error"] == "pbm_screening_not_found"
    well = cli_json(db, 0, "--actor", ACTOR, "pbm", "screen", "--id", "SCR-3",
                    "--patient", "PAT-3", "--sex", "male", "--procedure", "minor",
                    "--hb", "14", "--screened-on", "2026-12-01")
    assert well["screening"]["meets_target"] is True  # type: ignore[index]


def test_read_verbs_registered() -> None:
    for verb in ("compliance", "summary", "non-compliant"):
        assert not is_mutation([verb], "pbm"), verb
    for verb in ("screen", "plan", "salvage", "episode"):
        assert is_mutation([verb], "pbm"), verb
    assert not is_mutation(["plan"], "neonatal")  # area-scoped, not global
