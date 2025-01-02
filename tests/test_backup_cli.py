"""Backup commands through the CLI, including exit codes and roles."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import cli_json, cli_text
from test_backup import tamper
from test_operator_cli import assert_permission_denied, seed_cli_registry


@pytest.fixture()
def backup(tmp_path: Path) -> Path:
    return tmp_path / "backup.db"


def create_backup_cli(db: Path, target: Path, actor: str = "admin-1") -> dict[str, object]:
    return cli_json(db, 0, "--actor", actor, "backup", "create", str(target))


def test_backup_create_verify_restore(db_with_donor: Path, backup: Path, tmp_path: Path) -> None:
    payload = create_backup_cli(db_with_donor, backup)
    created = payload["backup"]
    assert isinstance(created, dict) and created["ok"] is True
    assert created["table_counts"]["donors"] == 1
    text = cli_text(db_with_donor, 0, "backup", "verify", str(backup))
    assert "\tok\t" in text
    restored = tmp_path / "restored.db"
    payload = cli_json(db_with_donor, 0, "--actor", "admin-1", "backup", "restore",
                       str(backup), "--to", str(restored))
    assert payload["backup"]["path"] == str(restored)
    listing = cli_json(restored, 0, "donor", "list")
    assert listing["count"] == 1
    refused = cli_json(db_with_donor, 1, "--actor", "admin-1", "backup", "restore",
                       str(backup), "--to", str(restored))
    assert refused["error"] == "restore_target_exists"


def test_backup_verify_failure_is_exit_1_payload(db_with_donor: Path, backup: Path,
                                                 tmp_path: Path) -> None:
    create_backup_cli(db_with_donor, backup)
    tamper(backup)
    payload = cli_json(db_with_donor, 1, "backup", "verify", str(backup))
    assert payload["backup"]["ok"] is False
    assert payload["backup"]["problems"]
    missing = cli_json(db_with_donor, 2, "backup", "verify", str(tmp_path / "absent.db"))
    assert missing["error"] == "backup_not_found"


def test_backup_mutations_need_admin(db_with_donor: Path, backup: Path, tmp_path: Path) -> None:
    seed_cli_registry(db_with_donor)
    denied = cli_json(db_with_donor, 1, "--actor", "nurse-1", "backup", "create", str(backup))
    assert_permission_denied(denied)
    assert not backup.exists()
    create_backup_cli(db_with_donor, backup)
    # Verify is a read: a viewer may check a backup.
    payload = cli_json(db_with_donor, 0, "--actor", "auditor-1", "backup", "verify", str(backup))
    assert payload["backup"]["ok"] is True
    denied = cli_json(db_with_donor, 1, "--actor", "nurse-1", "backup", "restore",
                      str(backup), "--to", str(tmp_path / "restored.db"))
    assert_permission_denied(denied)


def test_restore_onto_open_database(db_with_donor: Path, backup: Path) -> None:
    create_backup_cli(db_with_donor, backup)
    cli_json(db_with_donor, 0, "--actor", "nurse-1", "donor", "add", "--id", "D-2",
             "--name", "Second Donor", "--blood-group", "A+",
             "--date-of-birth", "1991-05-05")
    assert cli_json(db_with_donor, 0, "donor", "list")["count"] == 2
    cli_json(db_with_donor, 0, "--actor", "admin-1", "backup", "restore", str(backup),
             "--to", str(db_with_donor), "--force")
    assert cli_json(db_with_donor, 0, "donor", "list")["count"] == 1
