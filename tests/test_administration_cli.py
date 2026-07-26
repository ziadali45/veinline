"""Administration CLI: flow, verdict exits, payloads, role verbs."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation


def plan(db: Path, expect: int = 0, *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "administration", "plan", "EP-1",
                    "--ref", "PAT-9", "--unit", "U-100", "--component-type", "red_cells",
                    "--indication", "anaemia", "--volume-ml", "280", "--rate-ml-hr", "400",
                    "--consent-confirmed", "--at", "2027-01-01T09:00", *extra)


def vitals(db: Path, expect: int, observation: str, phase: str, at: str, *,
           temperature: str = "36.5") -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "administration", "vitals", "EP-1",
                    observation, "--phase", phase, "--temperature-c", temperature,
                    "--pulse", "72", "--systolic", "120", "--diastolic", "80", "--at", at)


def check(db: Path, expect: int, check_id: str = "CHK-1", *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "administration", "check", "EP-1",
                    check_id, "--checker-one", "nurse-1", "--checker-two", "nurse-2",
                    "--at", "2027-01-01T09:10", *extra)


def move(db: Path, expect: int, verb: str, event: str, at: str,
         *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "administration", verb, "EP-1", event,
                    "--at", at, *extra)


def started(db: Path) -> None:
    plan(db)
    vitals(db, 0, "OBS-1", "baseline", "2027-01-01T09:05")
    check(db, 0, "CHK-1", "--unit-match", "--patient-match")
    move(db, 0, "start", "EV-1", "2027-01-01T09:15")


def test_plan_to_standing_flow_json_and_text(db: Path) -> None:
    payload = plan(db)
    episode = payload["episode"]
    assert isinstance(episode, dict)
    assert episode["status"] == "planned" and episode["consent_confirmed"] is True
    vitals(db, 0, "OBS-1", "baseline", "2027-01-01T09:05")
    passed = check(db, 0, "CHK-1", "--unit-match", "--patient-match")
    assert passed["passed"] is True and passed["reason_codes"] == []
    move(db, 0, "start", "EV-1", "2027-01-01T09:15")
    vitals(db, 0, "OBS-2", "fifteen_minute", "2027-01-01T09:30", temperature="36.6")
    move(db, 0, "interrupt", "EV-2", "2027-01-01T09:45", "--infused-ml", "140",
         "--reason", "cannula check")
    move(db, 0, "resume", "EV-3", "2027-01-01T10:00")
    move(db, 0, "complete", "EV-4", "2027-01-01T10:14", "--infused-ml", "280")
    vitals(db, 0, "OBS-3", "completion", "2027-01-01T10:20", temperature="36.7")
    standing = cli_json(db, 0, "administration", "standing", "EP-1",
                        "--at", "2027-01-01T10:20")
    assert standing["ok"] is True
    duration, volume = standing["duration"], standing["volume"]
    assert isinstance(duration, dict) and isinstance(volume, dict)
    assert (duration["infusion_minutes"], duration["wall_minutes"]) == (44, 59)
    assert volume["residual_ml"] == 0 and volume["wastage_ml"] == 0
    rate = volume["actual_rate_ml_hr"]
    assert isinstance(rate, dict) and rate["fraction"] == "4200/11"
    text = cli_text(db, 0, "administration", "standing", "EP-1",
                    "--at", "2027-01-01T10:20")
    assert "EP-1\tPAT-9\tunit U-100" in text and "ok True" in text
    listing = cli_text(db, 0, "administration", "list", "--status", "completed")
    assert "EP-1" in listing and "completed" in listing
    empty = cli_text(db, 0, "administration", "list", "--patient", "PAT-2")
    assert empty.strip() == "no episodes"


def test_mismatch_check_and_blocked_start_exit_one(db: Path) -> None:
    plan(db)
    failed = check(db, 1, "CHK-1", "--patient-match")
    assert failed["passed"] is False
    assert failed["reason_codes"] == ["administration_unit_identity_mismatch"]
    blocked = move(db, 1, "start", "EV-1", "2027-01-01T09:15")
    assert blocked["error"] == "administration_unit_identity_mismatch"
    same = cli_json(db, 1, "--actor", ACTOR, "administration", "check", "EP-1", "CHK-2",
                    "--checker-one", "nurse-1", "--checker-two", "nurse-1", "--unit-match",
                    "--patient-match", "--at", "2027-01-01T09:12")
    assert same["reason_codes"] == ["administration_checkers_not_distinct"]
    standing = cli_json(db, 1, "administration", "standing", "EP-1",
                        "--at", "2027-01-01T09:20")
    assert standing["ok"] is False


def test_suspect_vitals_and_abandon_exit_codes(db: Path) -> None:
    started(db)
    suspect = vitals(db, 1, "OBS-2", "fifteen_minute", "2027-01-01T09:30", temperature="38.2")
    verdict = suspect["verdict"]
    assert isinstance(verdict, dict) and verdict["reaction_suspected"] is True
    assert verdict["temperature_delta_tenths"] == 17
    gone = move(db, 0, "abandon", "EV-2", "2027-01-01T09:35", "--infused-ml", "60",
                "--wastage-reason", "reaction_suspected")
    episode = gone["episode"]
    assert isinstance(episode, dict) and episode["wastage_reason"] == "reaction_suspected"
    vitals(db, 1, "OBS-3", "completion", "2027-01-01T09:40", temperature="38.1")
    standing = cli_json(db, 1, "administration", "standing", "EP-1",
                        "--at", "2027-01-01T09:40")
    volume = standing["volume"]
    assert isinstance(volume, dict) and volume["wastage_ml"] == 220


def test_bad_input_exits_two(db: Path) -> None:
    no_consent = cli_json(db, 2, "--actor", ACTOR, "administration", "plan", "EP-1",
                          "--ref", "PAT-9", "--unit", "U-100", "--component-type",
                          "red_cells", "--indication", "anaemia", "--volume-ml", "280",
                          "--rate-ml-hr", "400", "--at", "2027-01-01T09:00")
    assert no_consent["error"] == "administration_consent_not_confirmed"
    plan(db)
    for temperature in ("warm", "36.55"):
        bad = vitals(db, 2, "OBS-1", "baseline", "2027-01-01T09:05", temperature=temperature)
        assert bad["error"] == "bad_temperature"
    unknown = cli_json(db, 2, "--actor", ACTOR, "administration", "abandon", "EP-1", "EV-1",
                       "--infused-ml", "0", "--wastage-reason", "dropped_it",
                       "--at", "2027-01-01T09:20")
    assert unknown["error"] == "unknown_wastage_reason"
    missing = cli_json(db, 1, "administration", "standing", "EP-9")
    assert missing["error"] == "administration_episode_not_found"


def test_role_verbs_and_blank_actor(db: Path) -> None:
    for verb in ("plan", "check", "start", "interrupt", "resume", "complete", "abandon",
                 "vitals"):
        assert is_mutation([verb], "administration"), verb
    assert not is_mutation(["standing"], "administration")
    assert not is_mutation(["list"], "administration")
    assert_blank_actor(db, "administration", "plan", "EP-1", "--ref", "PAT-9",
                       "--unit", "U-100", "--component-type", "red_cells",
                       "--indication", "anaemia", "--volume-ml", "280",
                       "--rate-ml-hr", "400", "--consent-confirmed",
                       "--at", "2027-01-01T09:00")
