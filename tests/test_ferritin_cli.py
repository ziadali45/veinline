"""Ferritin CLI: exit 0/1 deficient-or-at-risk payload/2 unusable."""

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from veinline.roles import is_mutation


def record(db: Path, result_id: str, value: str, on: str, expect: int) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "ferritin", "record", "--id", result_id,
                    "--donor", "D-1", "--ferritin", value, "--assayed-on", on)


def test_record_status_history_exit_codes(db_with_donor: Path) -> None:
    payload = record(db_with_donor, "FER-1", "60", "2026-10-21", 0)
    assert payload["at_risk"] is False
    payload = record(db_with_donor, "FER-2", "12.5", "2026-12-20", 1)  # deficient
    result = payload["result"]
    assert isinstance(result, dict) and result["status"] == "deficient"
    assert result["ferritin_ng_ml"] == {"fraction": "25/2", "numerator": 25,
                                         "denominator": 2, "decimal": "12.5"}
    deferral = payload["deferral"]
    assert isinstance(deferral, dict) and deferral["deferred_until"] == "2027-03-20"
    status = cli_json(db_with_donor, 1, "ferritin", "status", "D-1", "--on", "2026-12-24")
    assert status["status"] == "deficient" and status["at_risk"] is True
    interval = status["interval"]
    assert isinstance(interval, dict) and interval["recommended_interval_days"] == 168
    history = cli_json(db_with_donor, 1, "ferritin", "history", "D-1")
    assert history["count"] == 2 and history["at_risk"] is True
    text = cli_text(db_with_donor, 1, "ferritin", "status", "D-1", "--on", "2026-12-24")
    assert "deficient" in text and "at risk" in text



def test_unusable_input_and_missing_donor(db_with_donor: Path) -> None:
    bad = cli_json(db_with_donor, 2, "--actor", ACTOR, "ferritin", "record", "--id", "FER-9",
                   "--donor", "D-1", "--ferritin", "not-a-number")
    assert bad["error"] == "bad_ferritin"
    missing = cli_json(db_with_donor, 1, "ferritin", "status", "D-404")
    assert missing["error"] == "donor_not_found"
    empty = cli_json(db_with_donor, 1, "ferritin", "status", "D-1")
    assert empty["latest"] is None


def test_read_verbs_registered() -> None:
    for verb in ("history", "status"):
        assert not is_mutation([verb], "ferritin"), verb
    for verb in ("record",):
        assert is_mutation([verb], "ferritin"), verb
    assert is_mutation(["status"], "hospital")  # area-scoped, not global
