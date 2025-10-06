"""Rare blood CLI: exit 0/1 no-match-or-QC-fail payload/2 unusable."""

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

REGISTER = ("--actor", ACTOR, "rare-blood", "register", "--donor", "D-1",
            "--phenotype", "jr_a_negative", "--negative", "Jra",
            "--negative", "K", "--country", "EG", "--centre", "Cairo centre",
            "--consent-contact", "--consent-international",
            "--registered-on", "2026-12-20")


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
                     "--on", "2026-12-24")
    assert found["found"] is True and found["donor_count"] == 1
    assert found["frozen_unit_count"] == 0
    by_phenotype = cli_json(db_with_donor, 0, "rare-blood", "search",
                            "--phenotype", "jr_a_negative", "--on", "2026-12-24")
    assert by_phenotype["required_antigens"] == ["Jra"]
    text = cli_text(db_with_donor, 0, "rare-blood", "search", "--antigen", "K",
                    "--on", "2026-12-24")
    assert "D-1\tO-\tJr(a-)\tactive" in text


def test_search_no_match_exit_one_with_payload(db_with_donor: Path) -> None:
    cli_json(db_with_donor, 0, *REGISTER)
    missing = cli_json(db_with_donor, 1, "rare-blood", "search",
                       "--phenotype", "rh_null", "--on", "2026-12-24")
    assert missing["found"] is False
    assert missing["donors"] == [] and missing["frozen_units"] == []
    definition = missing["definition"]
    assert isinstance(definition, dict)
    assert definition["frequency"]["fraction"] == "1/6000000"  # type: ignore[index]
    text = cli_text(db_with_donor, 1, "rare-blood", "search",
                    "--antigen", "Vel", "--on", "2026-12-24")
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
