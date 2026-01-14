"""Persistence for hospital service level agreements.

Definitions hang off a hospital's active billing contract: the SLA
is the service half of that commercial agreement, so a promise for
a hospital the contract does not belong to, or outside the dates
the contract runs, is refused rather than filed. One hospital
holds one SLA at a time -- overlapping promises would make every
breach verdict arguable. Measurements derive from the real order
and issue records in the period, never from hand-entered counts.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from veinline import sla
from veinline.billing import ContractStatus
from veinline.billing_store import BillingStore
from veinline.failures import block, reject
from veinline.hospital_store import HospitalStore
from veinline.orders import Urgency
from veinline.records import RecordT
from veinline.repository import Repository
from veinline.timeutil import format_datetime, require_aware, stored_datetime
from veinline.validation import require_identifier


class SlaStore(Repository):
    """SLA definitions, period measurements, and monthly scorecards."""

    def define(self, definition: sla.SlaDefinition, *, actor: str) -> sla.SlaDefinition:
        """Record one hospital's service promise under its contract."""
        checked = sla.validate_definition(definition)
        with self._write(actor) as recorder:
            HospitalStore(self._store).get_hospital(checked.hospital_id)
            contract = BillingStore(self._store).get_contract(checked.contract_id)
            if contract.hospital_id != checked.hospital_id:
                block(f"contract {checked.contract_id} belongs to "
                      f"{contract.hospital_id}, not {checked.hospital_id}",
                      "sla_contract_hospital_mismatch")
            if contract.status is not ContractStatus.ACTIVE:
                block(f"contract {checked.contract_id} is {contract.status.value}, "
                      "not active", "sla_contract_not_active")
            if not self._contract_covers(contract.starts_on, contract.ends_on, checked):
                block(f"sla {checked.sla_id} runs outside contract "
                      f"{checked.contract_id}", "sla_outside_contract")
            self._require_new("sla_definitions", checked.sla_id, "duplicate_sla")
            for other in self.list_definitions(hospital_id=checked.hospital_id, limit=1000):
                if other.overlaps(checked.effective_from, checked.effective_to):
                    block(f"hospital {checked.hospital_id} already holds sla "
                          f"{other.sla_id} over those dates", "sla_overlap")
            record = replace(checked, actor=recorder)
            self._insert("sla_definitions", record)
            detail = (f"{checked.hospital_id} on {checked.contract_id}; emergency "
                      f"{checked.emergency_minutes}m urgent {checked.urgent_minutes}m "
                      f"routine {checked.routine_minutes}m; fill target "
                      f"{checked.fill_rate_target} on-time {checked.on_time_target}; "
                      f"fee {checked.monthly_fee_minor} minor")
            self._audit_event(recorder, "sla.define", checked.sla_id, detail)
        return self.get_definition(checked.sla_id)

    @staticmethod
    def _contract_covers(starts_on: date, ends_on: date | None,
                         definition: sla.SlaDefinition) -> bool:
        if starts_on > definition.effective_from:
            return False
        if ends_on is None:
            return True
        return definition.effective_to is not None and definition.effective_to <= ends_on

    def get_definition(self, sla_id: str) -> sla.SlaDefinition:
        return self._get("sla_definitions", sla_id, "sla_not_found", sla.SlaDefinition)

    def _list(self, table: str, filters: dict[str, object], order: str,
              record_type: type[RecordT],
              page_range: tuple[int, int]) -> tuple[RecordT, ...]:
        return self._page(table, filters, order, record_type,
                          limit=page_range[0], offset=page_range[1])

    def list_definitions(self, *, hospital_id: str | None = None,
                         limit: int = 100, offset: int = 0) -> tuple[sla.SlaDefinition, ...]:
        return self._list("sla_definitions", {"hospital_id": hospital_id},
                          "effective_from, sla_id", sla.SlaDefinition, (limit, offset))


    def measure(self, measurement_id: str, sla_id: str, period_start: date,
                period_end: date, measured_at: datetime, *, actor: str,
                notes: str = "") -> sla.SlaMeasurement:
        """Measure one closed period from its real orders and issues.

        A breached period is recorded with the same care as a
        compliant one -- it is the evidence the credit rests on.
        Only recording errors refuse: an open period, a period the
        SLA does not cover, or a second measurement of one period.
        """
        require_aware(measured_at)
        checked_id = require_identifier(measurement_id, "measurement_id")
        if measured_at.date() <= period_end:
            block(f"period ending {period_end.isoformat()} has not closed",
                  "sla_measurement_period_open")
        with self._write(actor, at=measured_at) as recorder:
            definition = self.get_definition(sla_id)
            self._require_new("sla_measurements", checked_id, "duplicate_sla_measurement")
            if self._measurement_for(sla_id, period_start, period_end) is not None:
                block(f"sla {sla_id} already measured for "
                      f"{sla.period_label(period_start, period_end)}",
                      "duplicate_sla_measurement_period")
            orders = self._orders_in_period(definition, period_start, period_end)
            assessment = sla.assess_performance(definition, period_start, period_end,
                                                orders)
            record = sla.measurement_from_assessment(
                checked_id, assessment, measured_at, actor=recorder, notes=notes)
            self._insert("sla_measurements", record)
            for row in sla.urgency_measurements(checked_id, assessment):
                self._insert("sla_measurement_urgency", row)
            detail = (f"{sla.period_label(period_start, period_end)} "
                      f"{assessment.status.value}; {assessment.orders_count} orders "
                      f"fill {assessment.fill_rate} on-time {assessment.on_time_rate}; "
                      f"credit {assessment.credit_minor} minor")
            if assessment.breach_codes:
                detail += f"; {', '.join(assessment.breach_codes)}"
            action = "sla.breached" if assessment.breached else "sla.measured"
            self._audit_event(recorder, action, checked_id, detail)
        return self.get_measurement(checked_id)

    def _orders_in_period(self, definition: sla.SlaDefinition, period_start: date,
                          period_end: date) -> tuple[sla.OrderPerformance, ...]:
        start = datetime(period_start.year, period_start.month, period_start.day,
                         tzinfo=timezone.utc)
        close = start + timedelta(days=(period_end - period_start).days + 1)
        return self._orders_between(definition, start, close)

    def _orders_between(self, definition: sla.SlaDefinition, start: datetime,
                        close: datetime) -> tuple[sla.OrderPerformance, ...]:
        """Non-cancelled orders placed in the window, issues replayed.

        Issued units count distinct units issued before the window
        closed; completion is the issue that first filled the order,
        so a replacement unit after a return neither overfills the
        rate nor rewrites the delivery time.
        """
        bounds = (definition.hospital_id, format_datetime(start), format_datetime(close))
        rows = self._query(
            "SELECT o.order_id, o.urgency, o.placed_at,"
            " COALESCE(SUM(l.quantity), 0) AS required_units"
            " FROM hospital_orders o LEFT JOIN order_lines l ON l.order_id = o.order_id"
            " WHERE o.hospital_id = ? AND o.status != 'cancelled'"
            " AND o.placed_at >= ? AND o.placed_at < ?"
            " GROUP BY o.order_id ORDER BY o.placed_at, o.order_id", bounds)
        events = self._query(
            "SELECT i.order_id, iu.unit_id, i.issued_at FROM issues i"
            " JOIN issue_units iu ON iu.issue_id = i.issue_id"
            " JOIN hospital_orders o ON o.order_id = i.order_id"
            " WHERE o.hospital_id = ? AND o.placed_at >= ? AND o.placed_at < ?"
            " AND i.issued_at < ? ORDER BY i.issued_at, iu.unit_id",
            (*bounds, format_datetime(close)))
        issued: dict[str, list[tuple[str, datetime]]] = {}
        for event in events:
            issued.setdefault(str(event["order_id"]), []).append(
                (str(event["unit_id"]), stored_datetime(str(event["issued_at"]))))
        return tuple(self._performance(row, issued.get(str(row["order_id"]), []))
                     for row in rows)

    @staticmethod
    def _performance(row: sqlite3.Row, events: list[tuple[str, datetime]]) -> sla.OrderPerformance:
        required = int(row["required_units"])
        seen: set[str] = set()
        completed_at: datetime | None = None
        for unit_id, issued_at in events:
            seen.add(unit_id)
            if completed_at is None and len(seen) >= required:
                completed_at = issued_at
        return sla.OrderPerformance(
            completed_at, order_id=str(row["order_id"]),
            urgency=Urgency.parse(str(row["urgency"])),
            placed_at=stored_datetime(str(row["placed_at"])),
            required_units=required, issued_units=min(len(seen), required))

    def _measurement_for(self, sla_id: str, period_start: date,
                         period_end: date) -> sla.SlaMeasurement | None:
        rows = self._query_records(
            sla.SlaMeasurement,
            "SELECT * FROM sla_measurements WHERE sla_id = ? AND period_start = ?"
            " AND period_end = ?", (sla_id, period_start.isoformat(),
                                     period_end.isoformat()))
        return rows[0] if rows else None

    def get_measurement(self, measurement_id: str) -> sla.SlaMeasurement:
        return self._get("sla_measurements", measurement_id, "sla_measurement_not_found",
                         sla.SlaMeasurement)

    def list_measurements(self, *, sla_id: str | None = None,
                          hospital_id: str | None = None, limit: int = 100,
                          offset: int = 0) -> tuple[sla.SlaMeasurement, ...]:
        return self._list("sla_measurements",
                          {"sla_id": sla_id, "hospital_id": hospital_id},
                          "period_start, measurement_id", sla.SlaMeasurement,
                          (limit, offset))

    def urgency_rows(self, measurement_id: str) -> tuple[sla.UrgencyMeasurement, ...]:
        self.get_measurement(measurement_id)
        return self._list("sla_measurement_urgency",
                          {"measurement_id": measurement_id}, "urgency",
                          sla.UrgencyMeasurement, (10, 0))


    def scorecard(self, hospital_id: str, month_start: date,
                  month_end: date) -> sla.MonthlyScorecard:
        """One month judged across every SLA the hospital held in it.

        An SLA that started or ended mid-month is judged on the
        clipped period it actually covered; one with no measurement
        for that period stands as missing, never silently compliant.
        """
        if sla.month_bounds(month_start.year, month_start.month) != (month_start, month_end):
            reject(f"{month_start.isoformat()}..{month_end.isoformat()} is not a month",
                   "bad_month_period")
        HospitalStore(self._store).get_hospital(hospital_id)
        entries = []
        previous_credits: list[int] = []
        previous_comparable = True
        prev_start, prev_end = sla.previous_month_bounds(month_start)
        for definition in self.list_definitions(hospital_id=hospital_id, limit=1000):
            if not definition.overlaps(month_start, month_end):
                continue
            start = max(definition.effective_from, month_start)
            end = min(definition.effective_to or month_end, month_end)
            measurement = self._measurement_for(definition.sla_id, start, end)
            entries.append(sla.scorecard_entry(definition, month_start, month_end,
                                               measurement))
            if not definition.overlaps(prev_start, prev_end):
                previous_comparable = False
                continue
            prev_measurement = self._measurement_for(
                definition.sla_id, max(definition.effective_from, prev_start),
                min(definition.effective_to or prev_end, prev_end))
            if prev_measurement is None:
                previous_comparable = False
            else:
                previous_credits.append(prev_measurement.credit_minor)
        previous = (sum(previous_credits)
                    if previous_comparable and entries else None)
        return sla.build_scorecard(hospital_id, month_start, month_end, tuple(entries),
                                   previous_credit_minor=previous)


    def at_risk(self, hospital_id: str, at: datetime, *,
                within_minutes: int) -> tuple[sla.SlaDefinition, tuple[sla.AtRiskOrder, ...]]:
        """The chase list under the SLA in force at ``at``.

        Orders are replayed as of ``at``: units issued after that
        instant do not rescue an order retrospectively.
        """
        require_aware(at)
        HospitalStore(self._store).get_hospital(hospital_id)
        definition = next((item for item in self.list_definitions(
            hospital_id=hospital_id, limit=1000) if item.covers(at.date())), None)
        if definition is None:
            block(f"hospital {hospital_id} holds no sla on {at.date().isoformat()}",
                  "sla_not_in_force")
        start = datetime(definition.effective_from.year,
                         definition.effective_from.month,
                         definition.effective_from.day, tzinfo=timezone.utc)
        orders = self._orders_between(definition, start, at + timedelta(seconds=1))
        return definition, sla.assess_at_risk(definition, orders, at,
                                              within_minutes=within_minutes)
