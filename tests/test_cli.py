import io
import runpy
import sqlite3
import sys
from pathlib import Path

import pytest

import veinline.cli
from conftest import cli_json, cli_text, register_donor, run_cli
from veinline.cli import main


def test_init_reports_schema(db: Path) -> None:
    assert cli_json(db, 0, "init")["schema_version"] >= 1  # type: ignore[operator]


def test_donor_add_list_show_flow(db: Path) -> None:
    code, _ = register_donor(db)
    assert code == 0
    payload = cli_json(db, 0, "donor", "list")
    assert payload["count"] == 1
    assert payload["donors"][0]["blood_group"] == "O-"  # type: ignore[index]
    assert "Ada Example" in cli_text(db, 0, "donor", "show", "D-1")


def test_write_without_actor_fails_with_exit_2(db: Path) -> None:
    code, _ = run_cli(db, "donor", "add", "--id", "D-1", "--name", "Ada Example",
                      "--blood-group", "O-", "--date-of-birth", "1990-04-02")
    assert code == 2


def test_assess_ineligible_returns_exit_1(db: Path) -> None:
    register_donor(db)
    payload = cli_json(db, 1, "donor", "assess", "D-1", "--on", "2026-12-24")
    assert payload["eligible"] is False
    assert "haemoglobin_not_measured" in payload["reason_codes"]  # type: ignore[operator]


def compat(db: Path, donor: str, recipient: str) -> tuple[int, str]:
    return run_cli(db, "compat", "check", "--donor", donor, "--recipient", recipient,
                   "--component", "red_cells")


def test_compat_check_exit_codes(db: Path) -> None:
    code, text = compat(db, "O-", "AB+")
    assert code == 0
    assert "compatible" in text
    code, _ = compat(db, "AB+", "O-")
    assert code == 1


def test_bad_input_is_exit_2_with_error_code(db: Path) -> None:
    payload = cli_json(db, 2, "compat", "check", "--donor", "C+", "--recipient", "O-",
                       "--component", "red_cells")
    assert payload["error"] == "unknown_blood_group"


@pytest.mark.parametrize("argv", [[], ["bogus-command"], ["donor", "add"]])
def test_unusable_invocation_exits_two(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(argv, out=io.StringIO())
    assert caught.value.code == 2


def test_help_exits_zero() -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--help"], out=io.StringIO())
    assert caught.value.code == 0


def test_corrupt_database_is_exit_2_not_traceback(db: Path) -> None:
    db.write_bytes(b"this is not a sqlite database" * 64)
    assert cli_json(db, 2, "donor", "list")["error"] == "storage_error"



def test_compat_donors_for_lists_exact_groups(db: Path) -> None:
    payload = cli_json(db, 0, "compat", "donors-for", "--recipient", "A+",
                       "--component", "red_cells")
    assert payload == {"recipient": "A+", "component": "red_cells",
                       "donor_groups": ["O-", "O+", "A-", "A+"]}
    text = cli_text(db, 0, "compat", "donors-for", "--recipient", "O-",
                    "--component", "red_cells")
    assert text == "O-\n"
    plasma = cli_json(db, 0, "compat", "donors-for", "--recipient", "O-",
                      "--component", "plasma")
    assert plasma["donor_groups"] == ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"]



def test_damaged_database_is_exit_2_storage_error(db: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    cli_json(db, 0, "init")
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE donors")
    assert cli_json(db, 2, "donor", "list")["error"] == "storage_error"
    code, text = run_cli(db, "donor", "list")
    assert code == 2
    assert "error [storage_error]:" in text
    assert capsys.readouterr().err == ""


def test_module_entry_points_show_help(monkeypatch: pytest.MonkeyPatch,
                                       capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["veinline", "--help"])
    with pytest.raises(SystemExit) as module_exit:
        runpy.run_module("veinline", run_name="__main__")
    assert module_exit.value.code == 0
    assert "usage:" in capsys.readouterr().out
    assert veinline.cli.__file__ is not None
    with pytest.raises(SystemExit) as script_exit:
        runpy.run_path(veinline.cli.__file__, run_name="__main__")
    assert script_exit.value.code == 0
    assert "usage:" in capsys.readouterr().out


def test_hospital_show_reports_registered_customer(db: Path) -> None:
    added = cli_json(db, 0, "--actor", "nurse-1", "hospital", "add", "--id", "H-9",
                     "--name", "North General", "--contact", "lab@north.example")
    assert added["hospital"]["status"] == "active"  # type: ignore[index]
    shown = cli_json(db, 0, "hospital", "show", "H-9")
    assert shown["hospital"]["name"] == "North General"  # type: ignore[index]
    assert shown["hospital"]["contact"] == "lab@north.example"  # type: ignore[index]
    assert cli_text(db, 0, "hospital", "show", "H-9") == "H-9\tactive\tNorth General\n"
    missing = cli_json(db, 1, "hospital", "show", "H-404")
    assert missing["error"] == "hospital_not_found"
