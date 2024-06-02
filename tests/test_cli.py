import io
import json
from pathlib import Path

import pytest

from veinline.cli import main


def run_cli(db: Path, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(["--db", str(db), *argv], out=out)
    return code, out.getvalue()


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "service.db"


def test_init_reports_schema(db: Path) -> None:
    code, text = run_cli(db, "--json", "init")
    assert code == 0
    assert json.loads(text)["schema_version"] >= 1


def test_donor_add_list_show_flow(db: Path) -> None:
    code, _ = run_cli(
        db,
        "--actor",
        "nurse-1",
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
        "--sex",
        "female",
        "--weight-kg",
        "68",
    )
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
    run_cli(
        db,
        "--actor",
        "nurse-1",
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
