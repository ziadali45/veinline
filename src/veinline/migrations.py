"""Append-only schema migrations.

Each version is applied once, in order, inside its own transaction.
Existing versions are never edited after release: a schema change is a
new version appended here, so a database created by any earlier build
upgrades by replaying only the versions it has not seen.

Conventions shared by every table: timestamps are ISO-8601 UTC text,
dates are ISO calendar dates, booleans are 0/1 integers, and short
lists (such as eligibility reason codes) are JSON text. Money, where a
later area needs it, is integer USD cents.
"""

from __future__ import annotations

MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE donors (
            donor_id TEXT PRIMARY KEY,
            full_name TEXT NOT NULL,
            blood_group TEXT NOT NULL,
            date_of_birth TEXT NOT NULL,
            sex TEXT NOT NULL,
            weight_kg REAL,
            contact TEXT NOT NULL DEFAULT '',
            deferred_until TEXT,
            deferral_reason TEXT NOT NULL DEFAULT '',
            permanently_deferred INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE audit_log (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            occurred_at TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX audit_entity_idx ON audit_log (entity_type, entity_id);
        """,
    ),
)
