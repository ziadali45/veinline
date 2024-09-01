import io
import json
from pathlib import Path

import pytest

from conftest import register_donor, run_cli
from veinline.cli import main


def test_init_reports_schema(db: Path) -> None:
    code, text = run_cli(db, "--json", "init")
    assert code == 0
    assert json.loads(text)["schema_version"] >= 1


def test_donor_add_list_show_flow(db: Path) -> None:
    code, _ = register_donor(db)
    assert code == 0
    code, text = run_cli(db, "--json", "donor", "list")
    payload = json.loads(text)
    assert code == 0
    assert payload["count"] == 1
    assert payload["donors"][0]["blood_group"] == "O-"
    code, text = run_cli(db, "donor", "show", "D-1")
    assert code == 0
    assert "Ada Example" in text


def test_write_without_actor_fails_with_exit_2(db: Path) -> None:
    code, _ = run_cli(
        db,
        "donor",
        "add",
        "--id",
        "D-1",
        "--name",
        "Ada Example",
        "--blood-group",
        "O-",
        "--date-of-birth",
        "1990-04-02",
    )
    assert code == 2


def test_assess_ineligible_returns_exit_1(db: Path) -> None:
    register_donor(db)
    code, text = run_cli(db, "--json", "donor", "assess", "D-1", "--on", "2026-12-24")
    payload = json.loads(text)
    assert code == 1
    assert payload["eligible"] is False
    assert "haemoglobin_not_measured" in payload["reason_codes"]


def test_compat_check_exit_codes(db: Path) -> None:
    code, text = run_cli(
        db, "compat", "check", "--donor", "O-", "--recipient", "AB+", "--component", "red_cells"
    )
    assert code == 0
    assert "compatible" in text
    code, _ = run_cli(
        db, "compat", "check", "--donor", "AB+", "--recipient", "O-", "--component", "red_cells"
    )
    assert code == 1


def test_bad_input_is_exit_2_with_error_code(db: Path) -> None:
    code, text = run_cli(
        db,
        "--json",
        "compat",
        "check",
        "--donor",
        "C+",
        "--recipient",
        "O-",
        "--component",
        "red_cells",
    )
    assert code == 2
    assert json.loads(text)["error"] == "unknown_blood_group"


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
    code, text = run_cli(db, "--json", "donor", "list")
    assert code == 2
    assert json.loads(text)["error"] == "storage_error"
