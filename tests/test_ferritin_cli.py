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


def test_trend_at_risk_and_advise(db_with_donor: Path) -> None:
    record(db_with_donor, "FER-1", "60", "2026-10-21", 0)
    record(db_with_donor, "FER-2", "45", "2026-11-20", 0)
    record(db_with_donor, "FER-3", "30", "2026-12-20", 0)  # adequate, depleting
    trend = cli_json(db_with_donor, 1, "ferritin", "trend", "D-1")
    body = trend["trend"]
    assert isinstance(body, dict) and body["direction"] == "falling"
    slope = body["slope_per_day"]
    assert isinstance(slope, dict) and slope["fraction"] == "-1/2"
    assert body["projected_depletion_on"] == "2027-01-19"
    flagged = cli_json(db_with_donor, 1, "ferritin", "at-risk", "--on", "2026-12-24")
    assert flagged["count"] == 1
    advice = cli_json(db_with_donor, 0, "--actor", ACTOR, "ferritin", "advise",
                      "--id", "ADV-1", "--donor", "D-1", "--preparation", "ferrous_sulfate",
                      "--elemental-iron-mg", "65", "--doses-per-week", "3",
                      "--duration-days", "60", "--advised-on", "2026-12-24",
                      "--based-on", "FER-3")
    assert advice["advice"]["preparation"] == "ferrous_sulfate"  # type: ignore[index]


def test_unusable_input_and_missing_donor(db_with_donor: Path) -> None:
    bad = cli_json(db_with_donor, 2, "--actor", ACTOR, "ferritin", "record", "--id", "FER-9",
                   "--donor", "D-1", "--ferritin", "not-a-number")
    assert bad["error"] == "bad_ferritin"
    missing = cli_json(db_with_donor, 1, "ferritin", "status", "D-404")
    assert missing["error"] == "donor_not_found"
    empty = cli_json(db_with_donor, 1, "ferritin", "trend", "D-1")
    assert empty["trend"] is None


def test_read_verbs_registered() -> None:
    for verb in ("history", "status", "at-risk", "trend"):
        assert not is_mutation([verb], "ferritin"), verb
    for verb in ("record", "advise"):
        assert is_mutation([verb], "ferritin"), verb
    assert is_mutation(["status"], "hospital")  # area-scoped, not global


def test_status_without_any_result_and_adequate_text(db_with_donor: Path) -> None:
    empty = cli_json(db_with_donor, 1, "ferritin", "status", "D-1", "--on", "2026-12-24")
    assert empty["status"] is None and empty["latest"] is None
    assert empty["result_count"] == 0 and empty["at_risk"] is False
    assert cli_text(db_with_donor, 1, "ferritin", "status", "D-1") == \
        "D-1\tno ferritin result recorded\n"
    record(db_with_donor, "FER-1", "60", "2026-12-20", 0)
    text = cli_text(db_with_donor, 0, "ferritin", "status", "D-1", "--on", "2026-12-24")
    assert text == "D-1\t60 ng/mL\tadequate\t0 donations/year\tinterval 84d\n"


def test_rising_trend_text_has_no_projected_depletion(db_with_donor: Path) -> None:
    record(db_with_donor, "FER-1", "30", "2026-11-20", 0)
    record(db_with_donor, "FER-2", "60", "2026-12-20", 0)
    payload = cli_json(db_with_donor, 0, "ferritin", "trend", "D-1")
    body = payload["trend"]
    assert isinstance(body, dict) and body["direction"] == "rising"
    assert body["projected_depletion_on"] is None
    slope = body["slope_per_day"]
    assert isinstance(slope, dict) and slope["fraction"] == "1"
    text = cli_text(db_with_donor, 0, "ferritin", "trend", "D-1")
    assert text == "D-1\trising\tslope 30 ng/mL/30d\n"
