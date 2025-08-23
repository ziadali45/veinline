"""Haemoglobin CLI: exit 0/1 variant-or-ineligible payload/2 unusable."""

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

INDICES = ("--mcv", "72", "--mch", "22", "--mchc", "33", "--rbc", "6",
           "--haemoglobin", "13.2", "--haematocrit", "43.2")


def test_screen_then_record_trait_exit_codes(db_with_donor: Path) -> None:
    screen = cli_json(db_with_donor, 1, "--actor", ACTOR, "haemoglobin", "screen",
                      "--id", "SCR-1", "--donor", "D-1", "--screened-on",
                      "2026-12-24", *INDICES)
    body = screen["screening"]
    assert isinstance(body, dict) and body["step"] == "hplc_required"
    assert body["mentzer_index"] == {"fraction": "12", "numerator": 12,
                                     "denominator": 1, "decimal": "12"}
    assert body["next_tests"] == ["hplc"] and body["action_needed"] is True
    record = cli_json(db_with_donor, 1, "--actor", ACTOR, "haemoglobin", "record",
                      "--id", "HB-1", "--donor", "D-1", "--variant", "as",
                      "--tested-on", "2026-12-24", "--method", "second_sample_hplc",
                      *INDICES, "--hba2", "2.5", "--hbf", "0.5", "--variant-pct", "39")
    assert record["record"]["variant_label"] == "HbAS (sickle trait)"  # type: ignore[index]
    assert record["eligibility"]["eligible"] is True  # type: ignore[index]
    labels = record["labels"]
    assert isinstance(labels, dict)
    assert labels["neonatal"]["allowed"] is False  # type: ignore[index]
    assert labels["general"]["allowed"] is True  # type: ignore[index]
    # Confirmed trait closes screening but still exits 1: variant present.
    closed = cli_json(db_with_donor, 1, "--actor", ACTOR, "haemoglobin", "screen",
                      "--id", "SCR-2", "--donor", "D-1", *INDICES)
    assert closed["screening"]["step"] == "confirmed"  # type: ignore[index]
    text = cli_text(db_with_donor, 1, "--actor", ACTOR, "haemoglobin", "screen",
                    "--id", "SCR-3", "--donor", "D-1", "--fresh", *INDICES,
                    "--hba", "58", "--hba2", "2.5", "--hbf", "0.5", "--hbs", "39")
    assert "confirmation_required" in text and "Mentzer 12" in text


def test_record_normal_pattern_exits_zero(db_with_donor: Path) -> None:
    payload = cli_json(db_with_donor, 0, "--actor", ACTOR, "haemoglobin", "record",
                       "--id", "HB-1", "--donor", "D-1", "--variant", "aa",
                       "--rbc", "5", "--haemoglobin", "14", "--haematocrit", "42",
                       "--hba2", "2.5", "--hbf", "0.5", "--variant-pct", "0")
    record = payload["record"]
    assert isinstance(record, dict)
    indices = record["indices"]
    assert isinstance(indices, dict)
    assert indices["mcv_fl"]["fraction"] == "84"  # derived 42*10/5
    assert payload["labels"]["neonatal"]["label_text"] == \
        "sickle-negative (HbAA confirmed)"  # type: ignore[index]


def test_unusable_input_and_read_verbs(db_with_donor: Path) -> None:
    bad = cli_json(db_with_donor, 2, "--actor", ACTOR, "haemoglobin", "record",
                   "--id", "HB-9", "--donor", "D-1", "--variant", "as",
                   *INDICES, "--hba2", "2.5", "--hbf", "0.5", "--variant-pct", "2")
    assert bad["error"] == "variant_pattern_mismatch"
    missing = cli_json(db_with_donor, 2, "--actor", ACTOR, "haemoglobin", "screen",
                       "--id", "SCR-9", "--donor", "D-1", "--mcv", "72")
    assert missing["error"] == "missing_indices"
    assert_blank_actor(db_with_donor, "haemoglobin", "screen", "--id", "SCR-8",
                       "--donor", "D-1", *INDICES)
    assert is_mutation(["record"], "haemoglobin")
    assert is_mutation(["screen"], "haemoglobin")
    assert not is_mutation(["summary"], "haemoglobin")


def test_summary_donor_and_panel(db_with_donor: Path) -> None:
    empty = cli_json(db_with_donor, 1, "haemoglobin", "summary", "D-1")
    assert empty["variant"] is None and empty["latest"] is None
    assert cli_text(db_with_donor, 1, "haemoglobin", "summary", "D-1") == \
        "D-1\tno haemoglobin variant record\n"
    cli_json(db_with_donor, 1, "--actor", ACTOR, "haemoglobin", "record",
             "--id", "HB-1", "--donor", "D-1", "--variant", "beta_thal_trait",
             *INDICES, "--hba2", "5.5", "--hbf", "1.5", "--variant-pct", "0")
    summary = cli_json(db_with_donor, 1, "haemoglobin", "summary", "D-1")
    assert summary["variant"] == "beta_thal_trait"
    assert summary["action_needed"] is True
    labels = summary["labels"]
    assert isinstance(labels, dict)
    assert labels["neonatal"]["sickle_negative"] is True  # type: ignore[index]
    assert labels["neonatal"]["allowed"] is False  # type: ignore[index]
    panel = cli_json(db_with_donor, 1, "haemoglobin", "summary")
    assert panel["screened_donors"] == 1 and panel["recorded_donors"] == 1
    assert panel["carrier_rate"]["fraction"] == "1"  # type: ignore[index]
    rates = panel["prevalence"]
    assert isinstance(rates, list)
    thal = next(rate for rate in rates if rate["variant"] == "beta_thal_trait")
    assert thal["percent"]["fraction"] == "100"  # type: ignore[index]
    assert panel["sickle_negative_units"] == []
    text = cli_text(db_with_donor, 1, "haemoglobin", "summary")
    assert "beta-thalassaemia trait\t1/1\t100%" in text
    missing = cli_json(db_with_donor, 1, "haemoglobin", "summary", "D-404")
    assert missing["error"] == "donor_not_found"


def test_incomplete_indices_hplc_and_fractions(db_with_donor: Path) -> None:
    partial = cli_json(db_with_donor, 2, "--actor", ACTOR, "haemoglobin", "screen",
                       "--id", "SCR-1", "--donor", "D-1", "--mcv", "72",
                       "--rbc", "6", "--haemoglobin", "13.2")
    assert partial["error"] == "incomplete_indices"
    peaks = cli_json(db_with_donor, 2, "--actor", ACTOR, "haemoglobin", "screen",
                     "--id", "SCR-2", "--donor", "D-1", *INDICES, "--hbs", "39")
    assert peaks["error"] == "incomplete_hplc"
    fractions = cli_json(db_with_donor, 2, "--actor", ACTOR, "haemoglobin",
                         "record", "--id", "HB-1", "--donor", "D-1",
                         "--variant", "as", *INDICES)
    assert fractions["error"] == "missing_fractions"
    # Open screening with no record yet: summary still needs action.
    cli_json(db_with_donor, 1, "--actor", ACTOR, "haemoglobin", "screen",
             "--id", "SCR-3", "--donor", "D-1", *INDICES)
    summary = cli_json(db_with_donor, 1, "haemoglobin", "summary", "D-1")
    assert summary["action_needed"] is True and summary["screening_count"] == 1
