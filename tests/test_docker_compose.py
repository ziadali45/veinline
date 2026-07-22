"""Compose contract: one-shot CLI services over the volume database.

Docker is not available in the test environment, so the file is
checked as text for the services/commands/volume it must declare,
and the exact CLI argument sequences those services run are executed
through the real entry point against a fresh database file standing
in for the volume. The README Operations claims (metrics exit 0,
health degraded until the first backup, then ok) are the behaviour
asserted here.
"""

from __future__ import annotations

import json
from pathlib import Path

from conftest import run_cli
from veinline.backup import CURRENT_SCHEMA_VERSION

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_compose_declares_init_health_metrics_on_volume() -> None:
    for service in ("init:", "health:", "metrics:", "veinline:"):
        assert f"\n  {service}" in COMPOSE
    assert 'command: ["init"]' in COMPOSE
    assert 'command: ["health", "check"]' in COMPOSE
    assert 'command: ["--json", "health", "metrics"]' in COMPOSE
    assert COMPOSE.count("condition: service_completed_successfully") == 3
    assert "veinline-data:/data" in COMPOSE
    assert "\nvolumes:\n  veinline-data:" in COMPOSE
    assert "read_only: true" in COMPOSE
    assert "privileged" not in COMPOSE
    # The entrypoint supplies the volume database path Compose relies on.
    assert '"--db", "/data/veinline.db"' in DOCKERFILE
    assert 'VOLUME ["/data"]' in DOCKERFILE
    # The image healthcheck runs the real read-only health verdict
    # against the volume database, not a process-existence probe.
    assert "HEALTHCHECK" in DOCKERFILE
    assert '"health", "check"]' in DOCKERFILE


def test_compose_service_commands_run_as_documented(db: Path) -> None:
    code, text = run_cli(db, "init")
    assert code == 0 and f"schema {CURRENT_SCHEMA_VERSION}" in text
    code, text = run_cli(db, "--json", "health", "metrics")
    assert code == 0
    assert json.loads(text)["metrics"]["schema_version"] == CURRENT_SCHEMA_VERSION
    code, text = run_cli(db, "health", "check")
    assert code == 1 and "degraded" in text
    assert "backup_never_recorded" in text
    backup = db.parent / "backup.db"
    code, _ = run_cli(db, "--actor", "ops", "backup", "create", str(backup))
    assert code == 0 and backup.exists()
    code, text = run_cli(db, "health", "check")
    assert code == 0 and "health: ok" in text
