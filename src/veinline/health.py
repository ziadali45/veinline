"""Operational health classification and metrics snapshot model.

Pure domain: the store layer gathers facts about the database file
(integrity, schema, journal, pages, table counts, audit and backup
recency) and this module judges them. Keeping the judgement pure
means every status boundary is testable without a database, and the
reasons are exact stable strings an operator script can match on.

Status meanings: ``ok`` needs nothing, ``degraded`` serves traffic
but wants attention (stale backup, bloated freelist, schema behind
this build), ``failed`` must not be trusted (integrity or foreign
keys broken, schema newer than this build, file unreadable). The
CLI maps them to exits 0, 1, and 2 respectively.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum

# A service that has not audited or backed up in a week is drifting:
# the audit trail is the traceability record, and a backup older than
# that loses more than a week of donations on restore.
AUDIT_STALE_AFTER = timedelta(days=7)
BACKUP_STALE_AFTER = timedelta(days=7)
# Above a quarter free pages the file is mostly holes; VACUUM (via a
# backup/restore cycle) is due before page scans slow every query.
FREELIST_DEGRADED_ABOVE = Fraction(1, 4)
# Below this much free space on the database volume, backups and
# WAL growth are at risk; degraded, not failed, while writes work.
DISK_FREE_DEGRADED_BELOW = 100 * 1024 * 1024


class HealthStatus(ParseableEnum):
    OK = "ok"
    DEGRADED = "degraded"
    FAILED = "failed"

    @property
    def exit_code(self) -> int:
        return _EXIT_CODES[self]


_EXIT_CODES = {HealthStatus.OK: 0, HealthStatus.DEGRADED: 1, HealthStatus.FAILED: 2}


@dataclass(frozen=True)
class HealthFacts:
    """Everything the classifier judges, gathered read-only."""

    checked_at: datetime
    integrity_messages: tuple[str, ...] = ("ok",)
    foreign_key_violations: int = 0
    schema_version: int | None = None
    build_schema_version: int = 0
    journal_mode: str = ""
    page_count: int = 0
    freelist_count: int = 0
    page_size: int = 0
    table_counts: dict[str, int] = field(default_factory=dict)
    audit_last_at: datetime | None = None
    backup_last_at: datetime | None = None
    unreadable_reason: str | None = None
    data_dir_writable: bool = True
    temp_dir_writable: bool = True
    disk_free_bytes: int | None = None


@dataclass(frozen=True)
class HealthReport:
    """Judged health: status, exact reasons, and the facts behind it."""

    status: HealthStatus
    reasons: tuple[str, ...]
    checked_at: datetime
    integrity_messages: tuple[str, ...]
    foreign_key_violations: int
    schema_version: int | None
    build_schema_version: int
    journal_mode: str
    page_count: int
    freelist_count: int
    page_size: int
    table_counts: dict[str, int]
    audit_last_at: datetime | None
    backup_last_at: datetime | None
    data_dir_writable: bool = True
    temp_dir_writable: bool = True
    disk_free_bytes: int | None = None

    @property
    def total_rows(self) -> int:
        return sum(self.table_counts.values())

    @property
    def database_bytes(self) -> int:
        return self.page_count * self.page_size

    @property
    def freelist_ratio(self) -> Fraction | None:
        if self.page_count <= 0:
            return None
        return Fraction(self.freelist_count, self.page_count)

    def _age_seconds(self, moment: datetime | None) -> int | None:
        return None if moment is None else int((self.checked_at - moment).total_seconds())

    @property
    def audit_age_seconds(self) -> int | None:
        return self._age_seconds(self.audit_last_at)

    @property
    def backup_age_seconds(self) -> int | None:
        return self._age_seconds(self.backup_last_at)


def _recency_reasons(facts: HealthFacts) -> list[str]:
    reasons: list[str] = []
    for label, moment, limit in (
            ("audit", facts.audit_last_at, AUDIT_STALE_AFTER),
            ("backup", facts.backup_last_at, BACKUP_STALE_AFTER)):
        if moment is None:
            reasons.append(f"{label}_never_recorded")
        elif facts.checked_at - moment > limit:
            reasons.append(f"{label}_stale: last {moment.isoformat()},"
                           f" limit {limit.days} days")
    return reasons


def _environment_reasons(facts: HealthFacts) -> tuple[list[str], list[str]]:
    failed: list[str] = []
    degraded: list[str] = []
    if not facts.data_dir_writable:
        failed.append("data_dir_not_writable: database directory rejects writes")
    if not facts.temp_dir_writable:
        degraded.append("temp_dir_not_writable: scratch space rejects writes")
    if (facts.disk_free_bytes is not None
            and facts.disk_free_bytes < DISK_FREE_DEGRADED_BELOW):
        degraded.append(f"disk_free_low: {facts.disk_free_bytes} bytes free")
    return failed, degraded


def classify_health(facts: HealthFacts) -> HealthReport:
    """Judge ``facts``; failed reasons outrank degraded ones.

    Every applicable reason is listed, worst first, so one check run
    tells the operator everything to fix instead of one item per run.
    """
    require_aware(facts.checked_at, message="checked_at must carry a timezone")
    failed: list[str] = []
    degraded: list[str] = []
    if facts.unreadable_reason is not None:
        failed.append(facts.unreadable_reason)
    if facts.integrity_messages != ("ok",):
        failed.append("integrity_check_failed: " + "; ".join(facts.integrity_messages[:3]))
    if facts.foreign_key_violations > 0:
        failed.append(f"foreign_key_violations: {facts.foreign_key_violations}")
    schema, build = facts.schema_version, facts.build_schema_version
    readable = facts.unreadable_reason is None
    if readable:
        if schema is None or schema < 1:
            failed.append("schema_version_missing: no migrations applied")
        elif schema > build:
            failed.append(f"schema_version_newer_than_build: {schema} > {build}")
        elif schema < build:
            degraded.append(f"schema_behind_build: {schema} < {build}")
        if facts.page_count <= 0:
            failed.append("database_has_no_pages")
    if facts.journal_mode and facts.journal_mode.lower() != "wal":
        degraded.append(f"journal_mode_not_wal: {facts.journal_mode}")
    if facts.page_count > 0:
        ratio = Fraction(facts.freelist_count, facts.page_count)
        if ratio > FREELIST_DEGRADED_ABOVE:
            degraded.append(f"freelist_ratio_high: {ratio} of pages free")
    env_failed, env_degraded = _environment_reasons(facts)
    failed.extend(env_failed)
    degraded.extend(env_degraded)
    if readable:
        degraded.extend(_recency_reasons(facts))
    status = (HealthStatus.FAILED if failed else
              HealthStatus.DEGRADED if degraded else HealthStatus.OK)
    return HealthReport(
        status=status, reasons=tuple(failed + degraded), checked_at=facts.checked_at,
        integrity_messages=facts.integrity_messages,
        foreign_key_violations=facts.foreign_key_violations, schema_version=schema,
        build_schema_version=build, journal_mode=facts.journal_mode,
        page_count=facts.page_count, freelist_count=facts.freelist_count,
        page_size=facts.page_size, table_counts=dict(facts.table_counts),
        audit_last_at=facts.audit_last_at, backup_last_at=facts.backup_last_at,
        data_dir_writable=facts.data_dir_writable,
        temp_dir_writable=facts.temp_dir_writable,
        disk_free_bytes=facts.disk_free_bytes)


@dataclass(frozen=True)
class MetricsSnapshot:
    """Exact operational counts at one instant; ratios stay Fractions.

    ``pending_recalls`` counts recalls with at least one sibling unit
    still quarantined awaiting disposition; ``open_lookbacks`` is the
    separate lookback-case queue. ``units_by_status`` carries every
    component status, zero-filled, so consumers never guess a key.
    """

    taken_at: datetime
    donors: int
    donations: int
    units_by_status: dict[str, int]
    open_orders: int
    total_orders: int
    pending_recalls: int
    pending_recall_units: int
    open_lookbacks: int
    audit_rows: int
    schema_version: int

    @property
    def total_units(self) -> int:
        return sum(self.units_by_status.values())

    def _share(self, part: int, whole: int) -> Fraction | None:
        return Fraction(part, whole) if whole > 0 else None

    @property
    def available_share(self) -> Fraction | None:
        return self._share(self.units_by_status.get("available", 0), self.total_units)

    @property
    def open_order_share(self) -> Fraction | None:
        return self._share(self.open_orders, self.total_orders)

    @property
    def donations_per_donor(self) -> Fraction | None:
        return self._share(self.donations, self.donors)
