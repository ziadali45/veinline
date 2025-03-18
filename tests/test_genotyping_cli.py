"""CLI outcome tests for molecular genotyping commands."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, register_donor


def record(db: Path, expect: int = 0, donor: str = "D-1", *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "genotype", "record", donor,
                    "--tested-at", "2026-12-20T09:30", *extra)


def section(payload: dict[str, object], key: str) -> dict[str, object]:
    value = payload[key]
    assert isinstance(value, dict)
    return value


def test_record_show_and_predict(db_with_donor: Path) -> None:
    payload = record(db_with_donor, 0, "D-1", "--call", "ABO=O/O", "--call", "RHD=01EL.1/01N.01",
                     "--call", "FY=02N.01/02N.01", "--call", "KEL=02/02", "--notes", "run 7")
    genotype, predicted = section(payload, "genotype"), section(payload, "predicted")
    assert genotype["notes"] == "run 7"
    assert genotype["calls"] == [
        {"gene": "ABO", "alleles": ["ABO*O", "ABO*O"], "homozygous": True},
        {"gene": "RHD", "alleles": ["RHD*01EL.1", "RHD*01N.01"], "homozygous": False},
        {"gene": "KEL", "alleles": ["KEL*02", "KEL*02"], "homozygous": True},
        {"gene": "FY", "alleles": ["FY*02N.01", "FY*02N.01"], "homozygous": True}]
    assert predicted["predicted_blood_group"] == "O+"  # DEL donor, serology O-
    assert predicted["d_expression"] == "del"
    assert predicted["negative_antigens"] == ["K", "Fya", "Fyb"]
    assert predicted["antigen_negative_set"] == ["Fya", "Fyb", "K"]
    flags = predicted["variant_flags"]
    assert isinstance(flags, list)
    assert [flag["code"] for flag in flags if isinstance(flag, dict)] == \
        ["del_d", "fy_gata_silencing"]
    assert section(predicted, "rare")["reasons"] == ["fy_a_b_negative"]
    shown = cli_json(db_with_donor, 0, "genotype", "show", "D-1")
    assert section(shown, "genotype") == genotype
    again = cli_json(db_with_donor, 0, "genotype", "predict", "D-1")
    assert section(again, "predicted") == predicted
    text = cli_text(db_with_donor, 0, "genotype", "predict", "D-1")
    assert "D-1\tpredicted O+\tnegative K,Fya,Fyb" in text
    assert "variants del_d,fy_gata_silencing" in text


def test_record_error_codes(db_with_donor: Path) -> None:
    assert record(db_with_donor, 2, "D-1")["error"] == "genotype_without_calls"
    assert record(db_with_donor, 2, "D-1", "--call", "KEL=01/03")["error"] == "unknown_allele"
    assert record(db_with_donor, 2, "D-1", "--call", "KEL01")["error"] == \
        "malformed_genotype_call"
    assert record(db_with_donor, 2, "D-1", "--call", "HLA=01/02")["error"] == "unknown_gene"
    assert record(db_with_donor, 1, "D-404", "--call", "KEL=01/02")["error"] == "donor_not_found"
    no_actor = cli_json(db_with_donor, 2, "genotype", "record", "D-1", "--call", "KEL=01/02")
    assert no_actor["error"] == "blank_actor"
    assert cli_json(db_with_donor, 1, "genotype", "show", "D-1")["error"] == "genotype_not_found"
    assert cli_json(db_with_donor, 1, "genotype", "predict", "D-404")["error"] == \
        "donor_not_found"


def test_discrepancies_exit_one_with_payload(db_with_donor: Path) -> None:
    record(db_with_donor, 0, "D-1", "--call", "ABO=O/O", "--call", "RHD=01EL.1/01N.01",
           "--call", "KEL=02/02")
    cli_json(db_with_donor, 0, "--actor", ACTOR, "phenotype", "record", "D-1",
             "--positive", "K", "--tested-at", "2026-12-20T10:00")
    payload = cli_json(db_with_donor, 1, "genotype", "discrepancies")
    assert (payload["count"], payload["discrepancy_count"],
            payload["unexplained_count"]) == (1, 2, 1)
    reports = payload["reports"]
    assert isinstance(reports, list) and isinstance(reports[0], dict)
    found = reports[0]["discrepancies"]
    assert isinstance(found, list)
    assert [(item["field"], item["explained"]) for item in found if isinstance(item, dict)] == \
        [("D", True), ("K", False)]
    text = cli_text(db_with_donor, 1, "genotype", "discrepancies", "D-1")
    assert "D\texplained_d_variant" in text and "UNEXPLAINED" in text


def test_discrepancies_concordant_exit_zero(db_with_donor: Path) -> None:
    record(db_with_donor, 0, "D-1", "--call", "ABO=O/O", "--call", "RHD=01N.01/01N.01")
    payload = cli_json(db_with_donor, 0, "genotype", "discrepancies", "D-1")
    assert payload["discrepancy_count"] == 0
    assert "no discrepancies" in cli_text(db_with_donor, 0, "genotype", "discrepancies")
    assert cli_json(db_with_donor, 1, "genotype", "discrepancies", "D-404")["error"] == \
        "donor_not_found"


def test_variant_donors_listing_and_filters(db_with_donor: Path) -> None:
    record(db_with_donor, 0, "D-1", "--call", "RHD=01W.1/01N.01", "--call", "KEL=02/02")
    assert register_donor(db_with_donor, "D-2", "A+")[0] == 0
    record(db_with_donor, 0, "D-2", "--call", "RHD=01W.2/01N.01", "--call", "KEL=01/01")
    payload = cli_json(db_with_donor, 0, "genotype", "variant-donors", "--variant", "weak_d",
                       "--on", "2026-12-24")
    assert payload["variant"] == "weak_d" and payload["count"] == 2
    narrowed = cli_json(db_with_donor, 0, "genotype", "variant-donors", "--variant", "weak-d",
                        "--antigen", "K", "--active-only", "--on", "2026-12-24")
    donors = narrowed["donors"]
    assert isinstance(donors, list) and len(donors) == 1
    assert isinstance(donors[0], dict) and donors[0]["donor_id"] == "D-1"
    empty = cli_text(db_with_donor, 0, "genotype", "variant-donors", "--variant", "partial_d")
    assert "no donors with variant partial_d" in empty
    bad = cli_json(db_with_donor, 2, "genotype", "variant-donors", "--variant", "bombay")
    assert bad["error"] == "unknown_variant_flag"


def test_cli_correction_flow_and_partial_prediction(db_with_donor: Path) -> None:
    record(db_with_donor, 0, "D-1", "--call", "KEL=01/02")
    refused_payload = record(db_with_donor, 1, "D-1", "--call", "KEL=02/02")
    assert refused_payload["error"] == "correction_reason_required"
    corrected = record(db_with_donor, 0, "D-1", "--call", "KEL=02/02",
                       "--correction-reason", "repeat panel")
    predicted = section(corrected, "predicted")
    # A KEL-only panel predicts no ABO/D: nulls, never invented negatives.
    assert predicted["abo_group"] is None and predicted["d_positive"] is None
    assert predicted["predicted_blood_group"] is None
    assert predicted["negative_antigens"] == ["K"]
    text = cli_text(db_with_donor, 0, "genotype", "show", "D-1")
    assert "D-1\tKEL KEL*02/KEL*02\tblood_group_genotyping_panel" in text
