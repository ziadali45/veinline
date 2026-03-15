"""Real observability signals: Prometheus gauges and Sentry errors.

The gauges here are not process counters accumulated since startup
(a CLI process lives for one command); they are set, at exposition
time, from a ``MetricsSnapshot`` counted read-only from the actual
database file by ``HealthStore.metrics``. A fresh registry per call
keeps repeated invocations in one process (tests, embedders) from
colliding on duplicate registration, and every value is traceable
to a ``COUNT`` over real rows.

Error tracking is opt-in through ``VEINLINE_SENTRY_DSN``: unset or
blank means no Sentry client is created and nothing leaves the
machine. When set, only unhandled exceptions are captured (coded
domain errors are answers, not crashes), with frame variables,
argv, and breadcrumbs scrubbed before sending, because CLI locals
and arguments can carry donor identifiers.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import sentry_sdk
from prometheus_client import CollectorRegistry, Gauge, generate_latest
from sentry_sdk.transport import Transport
from sentry_sdk.utils import BadDsn

from veinline import __version__
from veinline.errors import ValidationError
from veinline.health import MetricsSnapshot

SENTRY_DSN_ENV = "VEINLINE_SENTRY_DSN"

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


def _scrub_event(event: Any, _hint: dict[str, Any]) -> Any:
    """Drop anything that could carry donor data before sending."""
    event.pop("extra", None)  # holds sys.argv: actor and donor ids
    event.pop("breadcrumbs", None)
    event.pop("user", None)
    for value in event.get("exception", {}).get("values", []):
        for frame in value.get("stacktrace", {}).get("frames", []):
            frame.pop("vars", None)
    return event


def init_error_tracking(environ: Mapping[str, str] | None = None, *,
                        transport: Transport | None = None) -> bool:
    """Initialise Sentry iff ``VEINLINE_SENTRY_DSN`` is set non-blank.

    Returns whether tracking is on. A malformed DSN is a coded
    configuration error, never silently ignored: an operator who
    asked for error tracking must learn it is not happening.
    ``transport`` is injectable so tests capture real envelopes
    without network access.
    """
    dsn = (os.environ if environ is None else environ).get(SENTRY_DSN_ENV, "").strip()
    if not dsn:
        return False
    try:
        sentry_sdk.init(
            dsn=dsn, transport=transport, release=f"veinline@{__version__}",
            traces_sample_rate=0.0, auto_session_tracking=False,
            data_collection={"user_info": False, "stack_frame_variables": False,
                             "database_query_data": False, "http_bodies": []},
            before_send=_scrub_event)
    except (BadDsn, ValueError) as exc:
        raise ValidationError(f"{SENTRY_DSN_ENV} is not a usable Sentry DSN: {exc}",
                              code="invalid_sentry_dsn") from exc
    return True


def error_tracking_active() -> bool:
    """Whether a live Sentry client would capture an exception."""
    return bool(sentry_sdk.get_client().is_active())


def disable_error_tracking() -> None:
    """Detach the Sentry client (tests and embedders turning it off)."""
    sentry_sdk.get_global_scope().set_client(None)


def capture_unhandled(exc: BaseException) -> str | None:
    """Capture an unhandled exception; ``None`` when tracking is off.

    Flushes briefly because a CLI process exits right after the
    error path and must not lose the event to interpreter shutdown.
    """
    if not error_tracking_active():
        return None
    event_id = sentry_sdk.capture_exception(exc)
    sentry_sdk.get_client().flush(timeout=2.0)
    return event_id
