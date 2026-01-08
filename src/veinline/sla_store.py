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

from dataclasses import replace
from datetime import date

from veinline import sla
from veinline.billing import ContractStatus
from veinline.billing_store import BillingStore
from veinline.failures import block
from veinline.hospital_store import HospitalStore
from veinline.repository import Repository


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

    def list_definitions(self, *, hospital_id: str | None = None,
                         limit: int = 100, offset: int = 0) -> tuple[sla.SlaDefinition, ...]:
        return self._page("sla_definitions", {"hospital_id": hospital_id},
                          "effective_from, sla_id", sla.SlaDefinition,
                          limit=limit, offset=offset)
