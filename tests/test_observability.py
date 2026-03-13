"""Observability: Prometheus gauges counted from the real database,
plus opt-in Sentry capture of unhandled exceptions."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from conftest import NOW, cli_json, register_donor, run_cli
from test_health_store import seed_service
from veinline import cli as cli_package
from veinline.backup import CURRENT_SCHEMA_VERSION
from veinline.cli import main
from veinline.errors import ValidationError
from veinline.health_store import HealthStore
from veinline.observability import (
    SENTRY_DSN_ENV,
    capture_unhandled,
    disable_error_tracking,
    error_tracking_active,
    init_error_tracking,
    prometheus_exposition,
)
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


# --- Sentry error tracking: opt-in, scrubbed, unhandled only ---


DSN = "https://public@example.invalid/1"


class FakeTransport(Transport):
    """Captures real Sentry envelopes in memory; no network."""

    def __init__(self) -> None:
        super().__init__()
        self.envelopes: list[Envelope] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)

    def event_payloads(self) -> list[dict[str, Any]]:
        return [item.payload.json for envelope in self.envelopes
                for item in envelope.items if item.type == "event"]


@pytest.fixture(autouse=True)
def _tracking_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(SENTRY_DSN_ENV, raising=False)
    disable_error_tracking()
    yield
    disable_error_tracking()


def test_unset_or_blank_dsn_creates_no_client() -> None:
    assert init_error_tracking({}) is False
    assert init_error_tracking({SENTRY_DSN_ENV: "  "}) is False
    assert error_tracking_active() is False
    assert capture_unhandled(RuntimeError("boom")) is None


def test_malformed_dsn_is_a_coded_error_not_silence() -> None:
    with pytest.raises(ValidationError) as caught:
        init_error_tracking({SENTRY_DSN_ENV: "not-a-dsn"})
    assert caught.value.code == "invalid_sentry_dsn"
    assert error_tracking_active() is False


def test_set_dsn_captures_scrubbed_event_payload() -> None:
    transport = FakeTransport()
    assert init_error_tracking({SENTRY_DSN_ENV: DSN}, transport=transport) is True
    assert error_tracking_active() is True
    donor_secret = "D-SECRET-1"  # a local that must never be sent
    try:
        _explode(donor_secret)
    except RuntimeError as exc:
        event_id = capture_unhandled(exc)
    assert event_id
    (payload,) = transport.event_payloads()
    assert payload["event_id"] == event_id
    assert payload["release"].startswith("veinline@")
    (value,) = payload["exception"]["values"]
    assert value["type"] == "RuntimeError"
    assert "boom near" in value["value"]
    assert "extra" not in payload  # sys.argv carries actor/donor ids
    assert "breadcrumbs" not in payload
    assert all("vars" not in frame
               for frame in value["stacktrace"]["frames"])


def _explode(secret: str) -> None:
    raise RuntimeError(f"boom near {secret}")


def _boom_store(*_args: object, **_kwargs: object) -> object:
    raise RuntimeError("store exploded")


def test_cli_unhandled_without_dsn_is_coded_and_uncaptured(
        monkeypatch: pytest.MonkeyPatch, db: Path) -> None:
    monkeypatch.setattr(cli_package, "Store", _boom_store)
    out = io.StringIO()
    assert main(["--db", str(db), "--json", "init"], out=out) == 2
    assert json.loads(out.getvalue())["error"] == "internal_error"
    assert error_tracking_active() is False


def test_cli_unhandled_with_dsn_is_captured_and_coded(
        monkeypatch: pytest.MonkeyPatch, db: Path) -> None:
    transport = FakeTransport()
    monkeypatch.setattr(
        cli_package, "init_error_tracking",
        lambda: init_error_tracking({SENTRY_DSN_ENV: DSN}, transport=transport))
    monkeypatch.setattr(cli_package, "Store", _boom_store)
    out = io.StringIO()
    assert main(["--db", str(db), "--json", "init"], out=out) == 2
    payload = json.loads(out.getvalue())
    assert payload["error"] == "internal_error"
    assert "store exploded" in payload["message"]
    (event,) = transport.event_payloads()
    assert event["exception"]["values"][0]["value"] == "store exploded"


def test_cli_coded_errors_are_not_captured(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    transport = FakeTransport()
    monkeypatch.setattr(
        cli_package, "init_error_tracking",
        lambda: init_error_tracking({SENTRY_DSN_ENV: DSN}, transport=transport))
    code, text = run_cli(tmp_path / "absent.db", "--json", "health", "metrics")
    assert code == 2
    assert json.loads(text)["error"] == "database_missing"
    assert transport.envelopes == []


def test_cli_malformed_dsn_env_exits_coded(
        monkeypatch: pytest.MonkeyPatch, db: Path) -> None:
    monkeypatch.setenv(SENTRY_DSN_ENV, "not-a-dsn")
    out = io.StringIO()
    assert main(["--db", str(db), "--json", "init"], out=out) == 2
    assert json.loads(out.getvalue())["error"] == "invalid_sentry_dsn"
