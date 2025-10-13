"""Rare blood CLI: exit 0/1 no-match-or-QC-fail payload/2 unusable."""

from pathlib import Path

import pytest

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

ON = ("--on", "2026-12-24")
REGISTER = ("--actor", ACTOR, "rare-blood", "register", "--donor", "D-1",
            "--phenotype", "jr_a_negative", "--negative", "Jra",
            "--negative", "K", "--country", "EG", "--centre", "Cairo centre",
            "--consent-contact", "--consent-international",
            "--registered-on", "2026-12-20")


@pytest.fixture()
def db_with_rare_donor(db_with_donor: Path) -> Path:
    cli_json(db_with_donor, 0, *REGISTER)
    return db_with_donor


def test_register_then_search_match(db_with_donor: Path) -> None:
    payload = cli_json(db_with_donor, 0, *REGISTER)
    entry = payload["registration"]
    assert isinstance(entry, dict)
    assert entry["negative_antigens"] == ["K", "Jra"]
    definition = entry["definition"]
    assert isinstance(definition, dict) and definition["label"] == "Jr(a-)"
    frequency = definition["frequency"]
    assert isinstance(frequency, dict)
    assert frequency["fraction"] == "1/100000"
    assert definition["one_in"]["fraction"] == "100000"  # type: ignore[index]
    found = cli_json(db_with_donor, 0, "rare-blood", "search",
                     "--antigen", "Jra", "--blood-group", "A+",
                     *ON)
    assert found["found"] is True and found["donor_count"] == 1
    assert found["frozen_unit_count"] == 0
    by_phenotype = cli_json(db_with_donor, 0, "rare-blood", "search",
                            "--phenotype", "jr_a_negative", *ON)
    assert by_phenotype["required_antigens"] == ["Jra"]
    text = cli_text(db_with_donor, 0, "rare-blood", "search", "--antigen", "K",
                    *ON)
    assert "D-1\tO-\tJr(a-)\tactive" in text


def test_search_no_match_exit_one_with_payload(db_with_rare_donor: Path) -> None:
    missing = cli_json(db_with_rare_donor, 1, "rare-blood", "search",
                       "--phenotype", "rh_null", *ON)
    assert missing["found"] is False
    assert missing["donors"] == [] and missing["frozen_units"] == []
    definition = missing["definition"]
    assert isinstance(definition, dict)
    assert definition["frequency"]["fraction"] == "1/6000000"  # type: ignore[index]
    text = cli_text(db_with_rare_donor, 1, "rare-blood", "search",
                    "--antigen", "Vel", *ON)
    assert text == "no matching rare donors or units\n"


def test_register_unusable_input_and_read_verbs(db_with_donor: Path) -> None:
    unproven = cli_json(db_with_donor, 2, "--actor", ACTOR, "rare-blood",
                        "register", "--donor", "D-1", "--phenotype", "bombay",
                        "--negative", "H", "--country", "EG",
                        "--centre", "Cairo centre", "--consent-contact")
    assert unproven["error"] == "missing_definition_antigens"
    unknown = cli_json(db_with_donor, 2, "rare-blood", "search",
                       "--antigen", "Xga")
    assert unknown["error"] == "unknown_rare_antigen"
    bad_code = cli_json(db_with_donor, 2, "--actor", ACTOR, "rare-blood",
                        "register", "--donor", "D-1", "--phenotype", "nope",
                        "--country", "EG", "--centre", "Cairo centre")
    assert bad_code["error"] == "unknown_rare_phenotype_code"
    assert_blank_actor(db_with_donor, "rare-blood", "register", "--donor", "D-1",
                       "--phenotype", "jr_a_negative", "--country", "EG",
                       "--centre", "Cairo centre", "--consent-contact")
    assert is_mutation(["register"], "rare-blood")
    assert is_mutation(["freeze"], "rare-blood")
    assert is_mutation(["thaw"], "rare-blood")
    assert is_mutation(["request"], "rare-blood")
    assert is_mutation(["request-advance"], "rare-blood")
    assert not is_mutation(["search"], "rare-blood")
    assert not is_mutation(["summary"], "rare-blood")


FREEZE = ("--actor", ACTOR, "rare-blood", "freeze", "--id", "FRZ-1",
          "--donor", "D-1", "--phenotype", "jr_a_negative",
          "--source-unit", "SRC-1", "--volume-ml", "280",
          "--negative", "Jra", "--negative", "K", "--location", "FREEZER-1",
          "--event-id", "EV-1", "--at", "2026-12-20T10:00")
THAW = ("--actor", ACTOR, "rare-blood", "thaw", "FRZ-1", "--id", "CHK-1",
        "--event-id", "EV-2", "--pre-freeze-rbc-ml", "210",
        "--recovered-rbc-ml", "182", "--haematocrit-pct", "45",
        "--haemolysis-pct", "0.5", "--residual-glycerol-pct", "0.25",
        "--pre-volume-ml", "300", "--post-volume-ml", "260",
        "--at", "2027-01-05T09:00")


def test_freeze_search_thaw_pass(db_with_rare_donor: Path) -> None:
    frozen = cli_json(db_with_rare_donor, 0, *FREEZE)
    unit = frozen["frozen_unit"]
    assert isinstance(unit, dict) and unit["status"] == "frozen"
    assert unit["frozen_expires_on"] == "2036-12-20"
    assert unit["glycerol_pct"]["fraction"] == "40"  # type: ignore[index]
    found = cli_json(db_with_rare_donor, 0, "rare-blood", "search",
                     "--antigen", "Jra", *ON)
    assert found["frozen_unit_count"] == 1 and found["donor_count"] == 1
    thawed = cli_json(db_with_rare_donor, 0, *THAW)
    assert thawed["passed"] is True
    check = thawed["check"]
    assert isinstance(check, dict)
    assert check["recovery_pct"]["fraction"] == "260/3"  # type: ignore[index]
    assert check["expires_at"] == "2027-01-19T09:00:00+00:00"
    assert thawed["frozen_unit"]["status"] == "thawed"  # type: ignore[index]
    summary_text = cli_text(db_with_rare_donor, 0, "rare-blood", "summary",
                            "--on", "2027-01-06")
    assert "thaw checks 1\tpass rate 1\tmean recovery 260/3%" in summary_text


def test_thaw_failure_exit_one_and_unusable(db_with_rare_donor: Path) -> None:
    cli_text(db_with_rare_donor, 0, *FREEZE)
    failed = cli_json(db_with_rare_donor, 1, *THAW[:-2], "--recovered-rbc-ml", "100",
                      "--at", "2027-01-05T09:00")
    # argparse keeps the last repeated flag: recovery 100/210 fails.
    assert failed["passed"] is False
    assert failed["check"]["reason_codes"] == ["recovery_below_80"]  # type: ignore[index]
    assert failed["frozen_unit"]["status"] == "discarded"  # type: ignore[index]
    again = cli_json(db_with_rare_donor, 1, *THAW)
    assert again["error"] == "frozen_unit_not_frozen"
    assert_blank_actor(db_with_rare_donor, "rare-blood", "freeze", "--id", "FRZ-2",
                       "--donor", "D-1", "--phenotype", "jr_a_negative",
                       "--source-unit", "SRC-2", "--volume-ml", "280",
                       "--location", "FREEZER-1", "--event-id", "EV-9")


REQUEST = ("--actor", ACTOR, "rare-blood", "request", "--id", "REQ-1",
           "--phenotype", "jr_a_negative", "--antigen", "Jra",
           "--antigen", "K", "--blood-group", "A+", "--units", "1",
           "--country", "GB", "--centre", "London centre",
           "--patient-ref", "PAT-7", "--urgency", "urgent",
           "--needed-by", "2026-12-23T10:00", "--at", "2026-12-20T10:00")


def test_request_advance_and_summary(db_with_rare_donor: Path) -> None:
    cli_json(db_with_rare_donor, 0, *FREEZE)
    created = cli_json(db_with_rare_donor, 0, *REQUEST)
    assert created["can_fulfil_locally"] is True
    assert created["assessment"]["recommendation"] == "frozen_stock"  # type: ignore[index]
    assert created["lead_time_hours"]["fraction"] == "72"  # type: ignore[index]
    for target, extra in (("searching", ()), ("matched", ("--matched-unit", "FRZ-1")),
                          ("shipped", ()), ("fulfilled", ())):
        moved = cli_json(db_with_rare_donor, 0, "--actor", ACTOR, "rare-blood",
                         "request-advance", "REQ-1", "--to", target, *extra,
                         "--at", "2026-12-21T09:00")
        assert moved["request"]["status"] == target  # type: ignore[index]
    summary = cli_json(db_with_rare_donor, 0, "rare-blood", "summary",
                       *ON)
    assert summary["registered_donors"] == 1 and summary["shipped_units"] == 1
    assert summary["fulfilled_requests"] == 1 and summary["action_needed"] is False
    definitions = summary["definitions"]
    assert isinstance(definitions, list) and len(definitions) == 12
    text = cli_text(db_with_rare_donor, 0, "rare-blood", "summary", *ON)
    assert "Jr(a-)\tdonors 1" in text


def test_request_shortfall_and_summary_action(db_with_donor: Path) -> None:
    short = cli_json(db_with_donor, 1, *REQUEST[:-2], "--units", "3",
                     "--at", "2026-12-20T10:00")
    assert short["can_fulfil_locally"] is False
    assert short["assessment"]["recommendation"] == "international_escalation"  # type: ignore[index]
    assert short["assessment"]["shortfall"] == 3  # type: ignore[index]
    summary = cli_json(db_with_donor, 1, "rare-blood", "summary",
                       *ON)
    assert summary["overdue_open_requests"] == 1
    assert summary["action_needed"] is True
    assert summary["thaw_pass_rate"] is None
