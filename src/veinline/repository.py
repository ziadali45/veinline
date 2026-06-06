"""Shared plumbing for the repository modules.

Every mutation follows the same contract: a non-blank actor for the
audit trail, and one transaction covering the write and its audit
rows. ``Repository._write`` is that contract in one place. Table and
column names are internal literals checked against a closed
allowlist; values are always bound parameters.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from enum import Enum
from typing import Protocol, TypeVar

from veinline.errors import NotFoundError, StorageError
from veinline.failures import block
from veinline.records import RecordT, from_row, from_rows, render_values
from veinline.store import Store, require_actor
from veinline.timeutil import require_aware
from veinline.validation import validate_page


class SnapshotRecord(Protocol):
    """A per-donor typing snapshot: whose it is and when it was tested."""

    @property
    def donor_id(self) -> str: ...

    @property
    def tested_at(self) -> datetime: ...


SnapshotT = TypeVar("SnapshotT", bound=SnapshotRecord)


# Primary-key column per table this area looks up by identifier.
# This mapping is also the closed allowlist of tables the helpers
# below will interpolate into SQL; column and ordering identifiers
# must match the identifier pattern. Anything else is a programming
# error and fails typed instead of reaching the database.
_KEY_COLUMNS = {
    "collection_sessions": "session_id", "component_units": "unit_id",
    "donations": "donation_id", "donor_assessments": "assessment_id",
    "donor_deferrals": "deferral_id", "donor_reactions": "reaction_id",
    "storage_locations": "location_id", "hospitals": "hospital_id",
    "hospital_orders": "order_id", "order_lines": "line_id",
    "allocations": "allocation_id", "crossmatches": "crossmatch_id",
    "issues": "issue_id", "shipments": "shipment_id",
    "custody_events": "event_id", "unit_returns": "return_id",
    "recipients": "recipient_ref", "transfusions": "transfusion_id",
    "shipment_temperatures": "reading_id", "adverse_events": "event_id",
    "recalls": "recall_id", "apheresis_machines": "machine_id",
    "apheresis_appointments": "appointment_id", "nonconformances": "nonconformance_id",
    "capa_actions": "capa_id", "quality_documents": "document_id",
    "operators": "actor",
    "price_lists": "price_list_id", "price_list_items": "price_list_id",
    "contracts": "contract_id", "invoices": "invoice_id", "invoice_lines": "line_id",
    "campaigns": "campaign_id", "contact_preferences": "donor_id",
    # Invitations are keyed by the (campaign, donor) pair; the campaign
    # column is the allowlist key for paging, and pair lookups spell
    # their own WHERE instead of using the single-key helpers.
    "invitations": "campaign_id",
    "vehicles": "vehicle_id", "session_plans": "plan_id", "plan_crew": "plan_id",
    "plan_checklist": "plan_id", "plan_route_stops": "plan_id",
    "reagent_lots": "lot_id", "consumable_movements": "movement_id",
    "consumable_par_levels": "item_type", "equipment": "equipment_id",
    "equipment_checks": "check_id",
    "qc_lots": "lot_id", "qc_runs": "run_id",
    "donor_screenings": "screening_id", "screening_findings": "screening_id",
    "transfer_requests": "transfer_id",
    # Transfer units and site targets are keyed by composite pairs;
    # the first column is the allowlist key for paging, and pair
    # lookups spell their own WHERE instead of the single-key helpers.
    "transfer_units": "transfer_id", "site_stock_targets": "location_id",
    "competency_definitions": "competency_id", "staff_members": "staff_id",
    "training_records": "training_id", "competency_assessments": "assessment_id",
    "neonatal_patients": "patient_ref", "neonatal_unit_cmv": "unit_id",
    "neonatal_aliquot_sets": "set_id", "neonatal_aliquots": "aliquot_id",
    "donor_phenotypes": "donor_id", "donor_genotypes": "donor_id",
    "audit_topics": "topic_id", "audit_cycles": "cycle_id",
    "audit_cases": "case_id", "audit_findings": "case_id",
    "audit_action_plans": "action_id",
    "cord_blood_units": "unit_id",
    "therapeutic_patients": "patient_ref", "therapeutic_courses": "course_id",
    "therapeutic_sessions": "session_id", "therapeutic_adverse_events": "event_id",
    "ferritin_results": "result_id", "iron_supplement_advice": "advice_id",
    "pbm_screenings": "screening_id", "pbm_plans": "plan_id",
    "pbm_cell_salvage": "salvage_id", "pbm_transfusion_episodes": "episode_id",
    "mtp_activations": "activation_id", "mtp_pack_issues": "pack_id",
    "eqa_schemes": "scheme_id", "eqa_distributions": "distribution_id",
    "eqa_samples": "sample_id", "eqa_results": "result_id",
    "eqa_corrective_links": "link_id",
    "donor_notifications": "notification_id", "notification_attempts": "attempt_id",
    "counselling_sessions": "session_id", "partner_notification_tasks": "task_id",
    "lab_samples": "sample_id", "lab_sample_transfers": "transfer_id",
    "pathogen_treatments": "treatment_id", "pathogen_quality_checks": "check_id",
    "accreditation_standards": "standard_id", "accreditation_clauses": "clause_id",
    "accreditation_evidence": "evidence_id", "accreditation_assessments": "assessment_id",
    "accreditation_findings": "finding_id", "accreditation_actions": "action_id",
    "hla_patient_typings": "patient_ref", "hla_donor_typings": "donor_id",
    "hla_antibody_panels": "panel_id", "hla_cci_episodes": "episode_id",
    "wastage_events": "event_id",
    "transfusion_reactions": "reaction_id",
    # Vitals/workup rows are keyed by (reaction, phase/test); the
    # reaction column is the allowlist key for paging.
    "reaction_vitals": "reaction_id", "reaction_workup_items": "reaction_id",
    "screening_algo_evaluations": "evaluation_id",
    "screening_algo_marker_results": "evaluation_id",
    "screening_algo_pools": "pool_id",
    "screening_algo_pool_members": "pool_id",
    "haemoglobin_variant_records": "record_id",
    "haemoglobin_screenings": "screening_id",
    "inventory_opt_policies": "policy_id",
    "inventory_opt_simulations": "simulation_id",
    "retention_profiles": "donor_id", "retention_snapshots": "snapshot_id",
    "reactivation_campaigns": "campaign_id",
    # Targets are keyed by the (campaign, donor) pair; campaign is
    # the allowlist key for paging, pair lookups spell their WHERE.
    "reactivation_targets": "campaign_id",
    "route_plans": "plan_id",
    # Stops are keyed by (plan, sequence); plan is the allowlist key.
    "route_plan_stops": "plan_id",
    "exchange_plans": "plan_id", "exchange_sessions": "session_id",
    "forecast_adv_models": "model_id", "forecast_adv_candidates": "model_id",
    "rare_donor_registrations": "donor_id", "frozen_rare_units": "frozen_unit_id",
    "rare_unit_events": "event_id", "thaw_wash_checks": "check_id",
    "international_rare_requests": "request_id",
    "rosters": "roster_id",
    # Shifts, requirements, and availability are keyed by composite
    # pairs/triples; the roster column is the allowlist key for paging.
    "roster_shifts": "roster_id", "roster_requirements": "roster_id",
    "roster_availability": "roster_id", "roster_assignments": "assignment_id",
    "donor_safety_events": "event_id", "donor_safety_followups": "followup_id",
    "appointment_session_plans": "plan_id", "donor_appointments": "appointment_id",
    "appointment_reminders": "reminder_id",
    "maintenance_schedules": "schedule_id", "maintenance_completions": "completion_id",
    "breakdowns": "breakdown_id", "spare_parts": "part_id", "spare_part_uses": "use_id",
    "service_contracts": "contract_id",
    "audit_dataset_submissions": "submission_id",
    # Completeness rows are keyed by (submission, field); the
    # submission column is the allowlist key for paging.
    "audit_dataset_completeness": "submission_id",
    "iron_program_enrolments": "enrolment_id", "iron_program_dispensing": "dispense_id",
    "cold_chain_qualifications": "qualification_id",
    # Checks and probes are keyed by composite pairs; the parent
    # column is the allowlist key for paging.
    "cold_chain_checks": "qualification_id",
    "cold_chain_mappings": "mapping_id",
    "cold_chain_mapping_probes": "mapping_id",
    "sla_definitions": "sla_id", "sla_measurements": "measurement_id",
    # Urgency rows are keyed by (measurement, urgency); the
    # measurement column is the allowlist key for paging.
    "sla_measurement_urgency": "measurement_id",
    "component_qc_samples": "sample_id",
    # Measurements are keyed by (sample, parameter); the sample
    # column is the allowlist key for paging.
    "component_qc_measurements": "sample_id",
    "eligibility_adv_assessments": "assessment_id",
    # Findings are keyed by (assessment, code); assessment is the
    # allowlist key for paging.
    "eligibility_adv_findings": "assessment_id",
    "committee_meetings": "meeting_id", "committee_actions": "action_id",
    "donor_panel_members": "donor_id",
    "fractionation_pools": "pool_id",
    # Members are keyed by (pool, unit); pool is the paging key.
    "fractionation_pool_members": "pool_id",
    "fractionation_shipments": "shipment_id",
    "fractionation_yields": "yield_id",
    "fractionation_lookback_cases": "case_id",
    "capacity_plans": "plan_id", "capacity_scenarios": "scenario_id",
    "shortage_assessments": "assessment_id", "shortage_actions": "action_id",
    "recall_campaigns": "campaign_id", "site_evaluations": "evaluation_id",
    "recall_campaign_outcomes": "outcome_id",
    "threshold_decisions": "decision_id",
    "consent_grants": "grant_id", "consent_withdrawals": "withdrawal_id",
    "remote_fridge_stock": "stock_id", "remote_issues": "issue_id",
}

# Audit entity types that differ from the action's prefix: unit and
# order actions are filed against the component unit / hospital order
# they move, not against a "unit" or "order" entity of their own.
_ENTITY_TYPES = {"order": "hospital_order", "unit": "component_unit"}

_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")


def _table(name: str) -> str:
    if name not in _KEY_COLUMNS:
        raise StorageError(f"table {name!r} is not in the repository allowlist")
    return name


def _key_column(table: str) -> str:
    """Primary-key column for an allowlisted table."""
    return _KEY_COLUMNS[_table(table)]


def _column(name: str) -> str:
    if not _IDENTIFIER.fullmatch(name):
        raise StorageError(f"column {name!r} is not a plain identifier")
    return name


def _order(clause: str) -> str:
    parts = [part.strip() for part in clause.split(",")]
    checked = []
    for part in parts:
        column, _, direction = part.partition(" ")
        if direction not in ("", "ASC", "DESC"):
            raise StorageError(f"ordering {clause!r} is not plain identifiers")
        checked.append(_column(column) + (f" {direction}" if direction else ""))
    return ", ".join(checked)


def fetch(store: Store, table: str, value: str, code: str) -> sqlite3.Row:
    key = _key_column(table)
    row = store.query_one(f"SELECT * FROM {table} WHERE {key} = ?", (value,))
    if row is None:
        raise NotFoundError(f"{key} {value} not found", code=code)
    return row


def require_new(store: Store, table: str, value: str, code: str) -> None:
    """Refuse a duplicate identifier before inserting it."""
    key = _key_column(table)
    if store.exists(f"SELECT 1 FROM {table} WHERE {key} = ?", (value,)):
        block(f"{key} {value} already exists", code)


def insert(store: Store, table: str, values: dict[str, object]) -> None:
    """Insert one row; column names are internal literals, values bound."""
    columns = ", ".join(_column(column) for column in values)
    placeholders = ", ".join("?" for _ in values)
    store.execute(
        f"INSERT INTO {_table(table)} ({columns}) VALUES ({placeholders})",
        tuple(values.values()),
    )


def update(store: Store, table: str, value: str, changes: dict[str, object]) -> None:
    """Update one row by primary key; see ``insert`` for the contract."""
    assignments = ", ".join(f"{_column(column)} = ?" for column in changes)
    key = _key_column(table)
    store.execute(
        f"UPDATE {_table(table)} SET {assignments} WHERE {key} = ?", (*changes.values(), value)
    )


def update_guarded(
    store: Store, table: str, value: str, changes: dict[str, object], guard: tuple[str, object]
) -> int:
    """Update one row only while its guard column still holds a value.

    The guarded status move (available -> reserved, issued ->
    return_quarantine, ...) is the lock that stops two writers moving
    the same row; the returned row count says whether this writer won.
    ``None`` change values write NULL, as in ``update``.
    """
    assignments = ", ".join(f"{_column(column)} = ?" for column in changes)
    key = _key_column(table)
    return store.execute(
        f"UPDATE {_table(table)} SET {assignments} WHERE {key} = ? AND {_column(guard[0])} = ?",
        (*changes.values(), value, guard[1]),
    )


def page(
    store: Store,
    table: str,
    filters: Sequence[tuple[str, object]],
    order: str,
    page_range: tuple[int, int],
    *,
    columns: str = "*",
) -> list[sqlite3.Row]:
    """Paged select with literal filter conditions and bound values.

    A filter value may be a tuple for ``IN (?, ...)`` conditions;
    its items are bound in order. ``columns`` is an internal literal
    column list, validated identifier by identifier.
    """
    where = f" WHERE {' AND '.join(condition for condition, _ in filters)}" if filters else ""
    bound: list[object] = []
    for _, value in filters:
        bound.extend(value if isinstance(value, tuple) else (value,))
    params = (*bound, *validate_page(*page_range))
    checked = (
        "*" if columns == "*"
        else ", ".join(_column(column.strip()) for column in columns.split(","))
    )
    sql = f"SELECT {checked} FROM {_table(table)}{where} ORDER BY {_order(order)} LIMIT ? OFFSET ?"
    return store.query(sql, params)


def get_record(
    store: Store, table: str, value: str, code: str, record_type: type[RecordT]
) -> RecordT:
    """Fetch one row by identifier and build its record in one step."""
    return from_row(record_type, fetch(store, table, value, code))


def insert_record(store: Store, table: str, record: object, **extra: object) -> None:
    """Insert a dataclass record; ``extra`` carries derived columns."""
    insert(store, table, render_values(record, storage=True, **extra))


def page_records(
    store: Store,
    table: str,
    filters: Sequence[tuple[str, object]],
    order: str,
    page_range: tuple[int, int],
    *,
    record_type: type[RecordT],
) -> tuple[RecordT, ...]:
    """Paged select built straight into records; see ``page``."""
    return from_rows(record_type, page(store, table, filters, order, page_range))


def chosen(candidates: list[tuple[str, object]]) -> list[tuple[str, object]]:
    """Drop optional filters the caller did not supply."""
    return [(condition, value) for condition, value in candidates if value is not None]


def audit(store: Store, actor: str, action: str, entity_id: str, detail: str) -> None:
    """Audit one mutation; the entity type is derived from the action.

    Actions in this area are named ``<entity>.<verb>`` (for example
    ``donation.collect``), so the entity type never needs repeating;
    the few prefixes filed under another entity live in
    ``_ENTITY_TYPES``. Areas whose actions do not follow the naming
    (``inventory.*``, ``lookback.*``) keep spelling the type out
    through ``Repository._audit``.
    """
    prefix = action.split(".", 1)[0]
    store.audit(actor, action, _ENTITY_TYPES.get(prefix, prefix), entity_id, detail)


def sum_by(rows: Sequence[sqlite3.Row], key: str, value: str = "n") -> dict[str, int]:
    """Total a grouped-count column by another column's value."""
    totals: dict[str, int] = {}
    for row in rows:
        group_value = str(row[key])
        totals[group_value] = totals.get(group_value, 0) + int(row[value])
    return totals


class Repository:
    """Base for area repositories sharing one :class:`Store`.

    Repositories own SQL for their tables and compose each other over
    the same connection, so a multi-area write still happens inside
    one transaction boundary opened on the shared store. The short
    helpers below are the one spelling of the calls every area makes;
    area code should not reach through ``self._store`` for them.
    """

    def __init__(self, store: Store) -> None:
        self._store = store

    @contextmanager
    def _write(self, actor: str, at: datetime | None = None) -> Iterator[str]:
        """One audited mutation: cleaned actor, aware instant, one transaction.

        Yields the cleaned actor for audit rows; every write inside,
        audit included, commits or rolls back together. Nested calls
        join the outer transaction.
        """
        cleaned = require_actor(actor)
        if at is not None:
            require_aware(at)
        with self._store.transaction():
            yield cleaned

    def _audit(
        self, actor: str, action: str, entity_type: str, entity_id: str, detail: str
    ) -> None:
        self._store.audit(actor, action, entity_type, entity_id, detail)

    def _audit_event(self, actor: str, action: str, entity_id: str, detail: str) -> None:
        """Audit with the entity type derived from the action; see ``audit``."""
        audit(self._store, actor, action, entity_id, detail)

    def _record_snapshot(self, checked: SnapshotT, *, actor: str, correction_reason: str,
                         noun: str, load: Callable[[str], SnapshotT | None],
                         corrections: Callable[[SnapshotT, SnapshotT], list[str]],
                         write: Callable[[SnapshotT], None],
                         summary: Callable[[SnapshotT], str]) -> SnapshotT:
        """Record one donor snapshot whole, with the correction contract.

        The area supplies how its snapshot loads, what counts as
        correcting it, how it is written, and how the audit row
        summarises it; donor existence, the correction-reason guard,
        the transaction, and the ``<noun>.recorded``/``.corrected``
        audit action are the shared contract around those.
        """
        with self._write(actor, at=checked.tested_at) as recorder:
            self._store.get_donor(checked.donor_id)
            existing = load(checked.donor_id)
            changes = corrections(existing, checked) if existing is not None else []
            suffix = self._correction_suffix(changes, correction_reason,
                                             checked.donor_id, noun)
            write(checked)
            action = f"{noun}.corrected" if changes else f"{noun}.recorded"
            self._audit_event(recorder, action, checked.donor_id, summary(checked) + suffix)
        return checked

    def _correction_suffix(self, changes: list[str], correction_reason: str,
                           donor_id: str, noun: str) -> str:
        """Guard a snapshot correction; return its audit-detail suffix.

        Snapshot stores (phenotype, genotype) replace a donor's panel
        whole: extending it is ordinary recording, but contradicting
        or dropping an established result needs a stated reason. The
        guard runs before any write; the suffix explains the change
        in the audit row written with it.
        """
        reason = correction_reason.strip()
        if changes and not reason:
            block(f"correcting {donor_id} {noun} ({'; '.join(changes)})"
                  " requires a correction reason", "correction_reason_required")
        return f"; corrected {'; '.join(changes)}; reason: {reason}" if changes else ""

    def _execute(self, sql: str, params: tuple[object, ...] = ()) -> int:
        return self._store.execute(sql, params)

    def _query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        return self._store.query(sql, params)

    def _query_records(self, record_type: type[RecordT], sql: str,
                       params: tuple[object, ...] = ()) -> tuple[RecordT, ...]:
        """Query rows built straight into records; see ``from_rows``."""
        return from_rows(record_type, self._query(sql, params))

    def _query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        return self._store.query_one(sql, params)

    def _exists(self, sql: str, params: tuple[object, ...] = ()) -> bool:
        return self._store.exists(sql, params)

    def _count(self, sql: str, params: tuple[object, ...] = ()) -> int:
        counted = self._store.scalar(sql, params)
        return int(counted) if isinstance(counted, int) else 0

    def _insert(self, table: str, record: object, **extra: object) -> None:
        insert_record(self._store, table, record, **extra)

    def _get(self, table: str, value: str, code: str, record_type: type[RecordT]) -> RecordT:
        return get_record(self._store, table, value, code, record_type)

    def _require_new(self, table: str, value: str, code: str) -> None:
        require_new(self._store, table, value, code)

    def _update(self, table: str, value: str, changes: dict[str, object]) -> None:
        update(self._store, table, value, changes)

    def _update_guarded(
        self, table: str, value: str, changes: dict[str, object], guard: tuple[str, object]
    ) -> int:
        """Guarded row update; see ``update_guarded`` for the contract."""
        return update_guarded(self._store, table, value, changes, guard)

    def _snapshot_donor_rows(self, table: str) -> list[sqlite3.Row]:
        """Donor rows joined to a per-donor snapshot table, in donor order.

        Phenotype and genotype snapshots are keyed by donor; the join
        guarantees a snapshot row for every donor returned, with the
        group and deferral columns list views need beside it.
        """
        return self._query(
            "SELECT donors.donor_id, donors.blood_group, donors.permanently_deferred,"
            f" donors.deferred_until FROM donors JOIN {_table(table)}"
            f" ON {table}.donor_id = donors.donor_id ORDER BY donors.donor_id")

    @staticmethod
    def _page_of(items: list[RecordT], limit: int, offset: int,
                 sort_key: Callable[[RecordT], tuple[bool, str]] | None = None,
                 ) -> tuple[RecordT, ...]:
        """Validate paging, optionally sort, and return one page."""
        validate_page(limit, offset)
        if sort_key is not None:
            items.sort(key=sort_key)
        return tuple(items[offset:offset + limit])

    def _count_where(self, table: str, column: str, value: object) -> int:
        """Rows in an allowlisted table whose column equals a bound value."""
        return self._count(
            f"SELECT COUNT(*) FROM {_table(table)} WHERE {_column(column)} = ?", (value,)
        )

    def _next_sequence(self, table: str, column: str, value: object) -> int:
        """Next 1-based sequence for a derived identifier scoped by a column.

        Scoped tables are append-only and callers run inside the write
        transaction, so COUNT+1 cannot race; ``_next_derived_id``
        additionally skips identifiers a user supplied by hand.
        """
        return self._count_where(table, column, value) + 1

    def _next_derived_id(self, table: str, column: str, value: str, prefix: str) -> str:
        """Derived ``<prefix>-<value>-<seq>`` id, skipping taken identifiers."""
        sequence = self._next_sequence(table, column, value)
        key = _key_column(table)
        while self._exists(f"SELECT 1 FROM {_table(table)} WHERE {_column(key)} = ?",
                           (f"{prefix}-{value}-{sequence}",)):
            sequence += 1
        return f"{prefix}-{value}-{sequence}"

    def _page(
        self,
        table: str,
        filters: dict[str, object],
        order: str,
        record_type: type[RecordT],
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[RecordT, ...]:
        """Paged records filtered by equality on the given columns.

        ``None`` filter values are dropped (the caller did not supply
        that filter); enum values are stored by their value. Column
        names are internal literals validated by ``page``.
        """
        conditions = [
            (f"{_column(column)} = ?", value.value if isinstance(value, Enum) else value)
            for column, value in filters.items()
            if value is not None
        ]
        return page_records(
            self._store, table, conditions, order, (limit, offset), record_type=record_type
        )
