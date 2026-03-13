"""Real observability signals: Prometheus exposition of live counts.

The gauges here are not process counters accumulated since startup
(a CLI process lives for one command); they are set, at exposition
time, from a ``MetricsSnapshot`` counted read-only from the actual
database file by ``HealthStore.metrics``. A fresh registry per call
keeps repeated invocations in one process (tests, embedders) from
colliding on duplicate registration, and every value is traceable
to a ``COUNT`` over real rows.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Gauge, generate_latest

from veinline.health import MetricsSnapshot

# (metric name, help text, snapshot attribute) for the plain gauges;
# units carry a status label and are registered separately below.
_PLAIN_GAUGES = (
    ("veinline_donors", "Registered donors.", "donors"),
    ("veinline_donations", "Recorded donations.", "donations"),
    ("veinline_open_orders", "Hospital orders not yet closed.", "open_orders"),
    ("veinline_total_orders", "Hospital orders ever placed.", "total_orders"),
    ("veinline_pending_recalls", "Recalls with sibling units quarantined.",
     "pending_recalls"),
    ("veinline_pending_recall_units", "Quarantined units awaiting recall disposition.",
     "pending_recall_units"),
    ("veinline_open_lookbacks", "Open lookback cases.", "open_lookbacks"),
    ("veinline_audit_rows", "Rows in the audit trail.", "audit_rows"),
    ("veinline_schema_version", "Applied schema migration version.", "schema_version"),
)


def prometheus_exposition(snapshot: MetricsSnapshot) -> str:
    """Render ``snapshot`` in Prometheus text exposition format."""
    registry = CollectorRegistry()
    for name, help_text, attribute in _PLAIN_GAUGES:
        gauge = Gauge(name, help_text, registry=registry)
        gauge.set(float(getattr(snapshot, attribute)))
    units = Gauge("veinline_units", "Component units by status.",
                  labelnames=("status",), registry=registry)
    for status, counted in sorted(snapshot.units_by_status.items()):
        units.labels(status=status).set(float(counted))
    return generate_latest(registry).decode("utf-8")
