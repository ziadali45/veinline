"""Data export/import commands through the CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import cli_json, cli_text
from test_operator_cli import assert_permission_denied, seed_cli_registry


@pytest.fixture()
def exported(tmp_path: Path) -> Path:
    return tmp_path / "export.jsonl"


def test_export_import_round_trip_via_cli(db_with_donor: Path, exported: Path,
                                          tmp_path: Path) -> None:
    payload = cli_json(db_with_donor, 0, "--actor", "admin-1", "data", "export", str(exported))
    assert payload["export"]["counts"] == {"donor": 1, "hospital": 0, "location": 0}
    fresh = tmp_path / "fresh.db"
    text = cli_text(fresh, 0, "--actor", "admin-1", "data", "import", str(exported),
                    "--dry-run")
    assert text.startswith("would import 1 records")
    assert cli_json(fresh, 0, "donor", "list")["count"] == 0
    payload = cli_json(fresh, 0, "--actor", "admin-1", "data", "import", str(exported))
    assert payload["import"]["total"] == 1 and payload["import"]["dry_run"] is False
    assert cli_json(fresh, 0, "donor", "list")["count"] == 1
    duplicate = cli_json(fresh, 1, "--actor", "admin-1", "data", "import", str(exported))
    assert duplicate["error"] == "import_duplicate"


def test_export_entity_selection_and_refusals(db_with_donor: Path, tmp_path: Path) -> None:
    exported = tmp_path / "donors.jsonl"
    payload = cli_json(db_with_donor, 0, "--actor", "admin-1", "data", "export",
                       str(exported), "--entity", "donor")
    assert payload["export"]["counts"] == {"donor": 1}
    refused = cli_json(db_with_donor, 1, "--actor", "admin-1", "data", "export",
                       str(exported), "--entity", "donor")
    assert refused["error"] == "export_exists"
    unknown = cli_json(db_with_donor, 2, "--actor", "admin-1", "data", "export",
                       str(tmp_path / "x.jsonl"), "--entity", "unit")
    assert unknown["error"] == "unknown_entity"
    missing = cli_json(db_with_donor, 2, "--actor", "admin-1", "data", "import",
                       str(tmp_path / "absent.jsonl"))
    assert missing["error"] == "import_not_found"


def test_data_mutations_need_admin(db_with_donor: Path, exported: Path) -> None:
    seed_cli_registry(db_with_donor)
    denied = cli_json(db_with_donor, 1, "--actor", "nurse-1", "data", "export", str(exported))
    assert_permission_denied(denied)
    cli_json(db_with_donor, 0, "--actor", "admin-1", "data", "export", str(exported))
    denied = cli_json(db_with_donor, 1, "--actor", "auditor-1", "data", "import",
                      str(exported), "--dry-run")
    assert_permission_denied(denied)
