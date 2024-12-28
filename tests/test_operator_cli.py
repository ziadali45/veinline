"""Operator commands and CLI role enforcement end to end."""

from __future__ import annotations

from pathlib import Path

from conftest import cli_json, cli_text, register_donor, run_cli


def add_operator(db: Path, actor: str, name: str, role: str, expect: int = 0) -> dict[str, object]:
    return cli_json(db, expect, "--actor", actor, "operator", "add",
                    "--actor-name", name, "--role", role)


def seed_cli_registry(db: Path) -> None:
    add_operator(db, "admin-1", "admin-1", "admin")
    add_operator(db, "admin-1", "nurse-1", "operator")
    add_operator(db, "admin-1", "auditor-1", "viewer")


def test_operator_lifecycle(db: Path) -> None:
    assert "no operators registered" in cli_text(db, 0, "operator", "list")
    payload = add_operator(db, "admin-1", "admin-1", "admin")
    assert payload["operator"] == {"actor": "admin-1", "role": "admin", "active": True}
    add_operator(db, "admin-1", "nurse-1", "operator")
    listing = cli_json(db, 0, "operator", "list")
    assert listing["count"] == 2
    text = cli_text(db, 0, "--actor", "admin-1", "operator", "deactivate", "nurse-1")
    assert "nurse-1\toperator\tinactive" in text
    denied = add_operator(db, "nurse-1", "nurse-2", "operator", expect=1)
    assert denied["error"] == "permission_denied"


def test_first_operator_must_be_admin_via_cli(db: Path) -> None:
    payload = add_operator(db, "nurse-1", "nurse-1", "operator", expect=1)
    assert payload["error"] == "first_operator_must_be_admin"
    payload = add_operator(db, "admin-1", "admin-1", "superuser", expect=2)
    assert payload["error"] == "unknown_role"


def test_empty_registry_keeps_single_operator_behaviour(db: Path) -> None:
    code, _ = register_donor(db)
    assert code == 0


def test_viewer_reads_but_cannot_mutate(db: Path) -> None:
    seed_cli_registry(db)
    code, _ = run_cli(db, "--actor", "auditor-1", "donor", "list")
    assert code == 0
    payload = cli_json(db, 1, "--actor", "auditor-1", "donor", "add", "--id", "D-1",
                       "--name", "Ada Example", "--blood-group", "O-",
                       "--date-of-birth", "1990-04-02")
    assert payload["error"] == "permission_denied"
    code, _ = run_cli(db, "--actor", "nurse-1", "donor", "add", "--id", "D-1",
                      "--name", "Ada Example", "--blood-group", "O-",
                      "--date-of-birth", "1990-04-02")
    assert code == 0


def test_unregistered_actor_denied_once_registry_exists(db: Path) -> None:
    seed_cli_registry(db)
    payload = cli_json(db, 1, "--actor", "ghost", "hospital", "add",
                       "--id", "H-1", "--name", "General")
    assert payload["error"] == "permission_denied"
    code, _ = run_cli(db, "--actor", "ghost", "hospital", "list")
    assert code == 0
    # A blank actor keeps the original exit-2 refusal.
    payload = cli_json(db, 2, "hospital", "add", "--id", "H-1", "--name", "General")
    assert payload["error"] == "blank_actor"
