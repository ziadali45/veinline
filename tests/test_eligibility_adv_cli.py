"""Advanced eligibility CLI: payloads and exit contract."""

from pathlib import Path

from conftest import ACTOR, cli_json, register_donor


def test_medications_catalogue_read(db: Path) -> None:
    payload = cli_json(db, 0, "eligibility", "medications")
    assert payload["count"] == 20
    filtered = cli_json(db, 0, "eligibility", "medications",
                        "--category", "anticoagulant")
    assert filtered["count"] == 5
    bad = cli_json(db, 2, "eligibility", "medications", "--category", "vitamin")
    assert bad["error"] == "unknown_medication_category"


def test_assess_eligible_exit_0(db: Path) -> None:
    register_donor(db)
    payload = cli_json(db, 0, "--actor", ACTOR, "eligibility", "assess", "D-1",
                       "--id", "EA-1", "--on", "2026-12-24",
                       "--systolic", "120", "--diastolic", "80", "--pulse", "64")
    assert payload["eligible"] is True and payload["decision"] == "eligible"
    assert payload["earliest_eligible_on"] == "2026-12-24"
