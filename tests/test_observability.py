"""Observability: Prometheus gauges counted from the real database."""

from __future__ import annotations

from pathlib import Path

from conftest import NOW, cli_json, register_donor, run_cli
from test_health_store import seed_service
from veinline.backup import CURRENT_SCHEMA_VERSION
from veinline.health_store import HealthStore
from veinline.observability import prometheus_exposition
from veinline.store import Store


def sample_lines(exposition: str) -> dict[str, float]:
    """Parse exposition samples (not HELP/TYPE) into name -> value."""
    samples: dict[str, float] = {}
    for line in exposition.splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.rpartition(" ")
            samples[name] = float(value)
    return samples


def test_prometheus_gauges_match_seeded_database(store: Store) -> None:
    seed_service(store)
    exposition = prometheus_exposition(HealthStore(store.path).metrics(now=NOW))
    assert "# TYPE veinline_units gauge" in exposition
    assert "# HELP veinline_donors Registered donors." in exposition
    samples = sample_lines(exposition)
    assert samples["veinline_donors"] == 2
    assert samples["veinline_donations"] == 2
    assert samples['veinline_units{status="available"}'] == 2
    assert samples['veinline_units{status="quarantined"}'] == 1
    assert samples['veinline_units{status="issued"}'] == 1
    assert samples['veinline_units{status="expired"}'] == 0
    assert samples["veinline_open_orders"] == 1
    assert samples["veinline_total_orders"] == 2
    assert samples["veinline_pending_recalls"] == 1
    assert samples["veinline_pending_recall_units"] == 1
    assert samples["veinline_open_lookbacks"] == 1
    assert samples["veinline_audit_rows"] == 2
    assert samples["veinline_schema_version"] == CURRENT_SCHEMA_VERSION


def test_prometheus_exposition_is_repeatable_in_one_process(store: Store) -> None:
    snapshot = HealthStore(store.path).metrics(now=NOW)
    assert prometheus_exposition(snapshot) == prometheus_exposition(snapshot)


def test_health_metrics_prometheus_flag_over_cli(db: Path) -> None:
    register_donor(db)
    code, text = run_cli(db, "health", "metrics", "--prometheus")
    assert code == 0
    samples = sample_lines(text)
    assert samples["veinline_donors"] == 1
    assert samples["veinline_donations"] == 0
    assert samples['veinline_units{status="available"}'] == 0
    assert samples["veinline_schema_version"] == CURRENT_SCHEMA_VERSION
    assert samples["veinline_audit_rows"] == 1


def test_prometheus_and_json_conflict_is_a_coded_error(db: Path) -> None:
    register_donor(db)
    payload = cli_json(db, 2, "health", "metrics", "--prometheus")
    assert payload["error"] == "conflicting_output_format"


def test_prometheus_on_missing_database_invents_no_zeros(tmp_path: Path) -> None:
    code, text = run_cli(tmp_path / "absent.db", "health", "metrics", "--prometheus")
    assert code == 2
    assert "error [database_missing]:" in text
    assert "veinline_donors" not in text
