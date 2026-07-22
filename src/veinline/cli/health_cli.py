"""Health commands: check and metrics, both read-only.

Registered as a ``cli.PureArea`` on purpose: the dispatcher opens a
``Store`` for database areas, and opening a store migrates and
switches the journal mode. A health check must observe the file as
it is -- including a corrupt one, which a store open would reject
before the check could report it. So this area takes the ``--db``
path and hands it to ``HealthStore``, which opens it read-only.
No actor is required; ``check``/``metrics`` are read verbs.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TextIO

from veinline.cli import common as cli
from veinline.errors import ValidationError
from veinline.health import HealthReport, MetricsSnapshot
from veinline.health_store import HealthStore
from veinline.observability import prometheus_exposition
from veinline.records import render_values


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "health", "operational health and metrics")
    check = commands.add_parser("check", help="integrity, schema, and recency verdict")
    metrics = commands.add_parser("metrics", help="exact operational counts snapshot")
    for parser in (check, metrics):
        cli.add_at_argument(parser)
    metrics.add_argument(
        "--prometheus", action="store_true",
        help="emit Prometheus text exposition instead of text/JSON")


def _check_payload(report: HealthReport) -> dict[str, object]:
    payload = render_values(report)
    payload["total_rows"] = report.total_rows
    payload["database_bytes"] = report.database_bytes
    payload["freelist_ratio"] = cli.fraction_payload(report.freelist_ratio, decimal=True)
    payload["audit_age_seconds"] = report.audit_age_seconds
    payload["backup_age_seconds"] = report.backup_age_seconds
    return {"health": payload}


def _check_text(report: HealthReport) -> str:
    lines = [
        f"health: {report.status.value}",
        f"schema: {report.schema_version} (build {report.build_schema_version})"
        f"\tjournal: {report.journal_mode or 'unknown'}"
        f"\tpages: {report.page_count} (free {report.freelist_count})"
        f"\trows: {report.total_rows}",
        f"audit last: {cli.iso_or_none(report.audit_last_at) or 'never'}"
        f"\tbackup last: {cli.iso_or_none(report.backup_last_at) or 'never'}",
        f"data dir writable: {report.data_dir_writable}"
        f"\ttemp writable: {report.temp_dir_writable}"
        f"\tdisk free bytes: {report.disk_free_bytes}",
    ]
    lines.extend(f"reason: {reason}" for reason in report.reasons)
    return "\n".join(lines)


def _metrics_payload(snapshot: MetricsSnapshot) -> dict[str, object]:
    payload = render_values(snapshot)
    payload["total_units"] = snapshot.total_units
    payload["available_share"] = cli.fraction_payload(snapshot.available_share, decimal=True)
    payload["open_order_share"] = cli.fraction_payload(snapshot.open_order_share, decimal=True)
    payload["donations_per_donor"] = cli.fraction_payload(
        snapshot.donations_per_donor, decimal=True)
    return {"metrics": payload}


def _metrics_text(snapshot: MetricsSnapshot) -> str:
    units = " ".join(f"{status}={counted}"
                     for status, counted in snapshot.units_by_status.items())
    return "\n".join([
        f"donors: {snapshot.donors}\tdonations: {snapshot.donations}",
        f"units: {snapshot.total_units}\t{units}",
        f"orders: open {snapshot.open_orders} of {snapshot.total_orders}",
        f"pending recalls: {snapshot.pending_recalls}"
        f" ({snapshot.pending_recall_units} units)"
        f"\topen lookbacks: {snapshot.open_lookbacks}",
        f"audit rows: {snapshot.audit_rows}",
    ])


def run(args: argparse.Namespace, out: TextIO) -> int:
    store = HealthStore(Path(args.db))
    if args.health_command == "check":
        report = store.check(now=cli.at_moment(args))
        cli.emit(args, _check_payload(report), _check_text(report), out)
        return report.status.exit_code
    snapshot = store.metrics(now=cli.at_moment(args))
    if args.prometheus:
        if args.json:
            raise ValidationError(
                "--prometheus and --json are mutually exclusive output formats",
                code="conflicting_output_format")
        out.write(prometheus_exposition(snapshot))
        return 0
    return cli.emit(args, _metrics_payload(snapshot), _metrics_text(snapshot), out)


AREA = cli.PureArea("health", register, run)
