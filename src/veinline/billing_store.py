"""Persistence for hospital contracts and billing.

Invoice generation prices the units actually issued to a hospital in
a period under its active contract's price list. Lines are stored
per unit so a unit can never be charged or credited twice on
non-cancelled invoices; that guard is checked here, inside the same
transaction as the invoice and its audit row.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from veinline.billing import (
    Contract,
    ContractStatus,
    PriceList,
    PriceListItem,
    contract_transition_refusal,
    validate_contract,
    validate_price_list,
)
from veinline.blood import ComponentType
from veinline.failures import block, missing
from veinline.hospital_store import HospitalStore
from veinline.repository import Repository
from veinline.store import Store
from veinline.validation import validate_page


class BillingStore(Repository):
    """Price lists, contracts, and invoices over a shared store."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._hospitals = HospitalStore(store)

    def create_price_list(self, price_list: PriceList, *, actor: str) -> PriceList:
        checked = validate_price_list(price_list)
        with self._write(actor) as creator:
            self._require_new("price_lists", checked.price_list_id, "duplicate_price_list")
            self._execute(
                "INSERT INTO price_lists (price_list_id, effective_from,"
                " irradiated_surcharge_minor, washed_surcharge_minor,"
                " emergency_delivery_fee_minor, notes) VALUES (?, ?, ?, ?, ?, ?)",
                (checked.price_list_id, checked.effective_from.isoformat(),
                 checked.irradiated_surcharge_minor, checked.washed_surcharge_minor,
                 checked.emergency_delivery_fee_minor, checked.notes))
            for item in checked.items:
                self._insert("price_list_items", item, price_list_id=checked.price_list_id)
            detail = f"effective {checked.effective_from.isoformat()}, {len(checked.items)} prices"
            self._audit_event(creator, "price_list.create", checked.price_list_id, detail)
        return self.get_price_list(checked.price_list_id)

    def _price_list_from(self, row: sqlite3.Row) -> PriceList:
        item_rows = self._query(
            "SELECT component_type, unit_price_minor FROM price_list_items"
            " WHERE price_list_id = ? ORDER BY component_type", (row["price_list_id"],))
        items = tuple(PriceListItem(ComponentType.parse(str(item["component_type"])),
                                    int(item["unit_price_minor"])) for item in item_rows)
        return PriceList(
            price_list_id=str(row["price_list_id"]),
            effective_from=date.fromisoformat(str(row["effective_from"])), items=items,
            irradiated_surcharge_minor=int(row["irradiated_surcharge_minor"]),
            washed_surcharge_minor=int(row["washed_surcharge_minor"]),
            emergency_delivery_fee_minor=int(row["emergency_delivery_fee_minor"]),
            notes=str(row["notes"]))

    def get_price_list(self, price_list_id: str) -> PriceList:
        row = self._query_one("SELECT * FROM price_lists WHERE price_list_id = ?",
                              (price_list_id,))
        if row is None:
            missing(f"price_list_id {price_list_id} not found", "price_list_not_found")
        return self._price_list_from(row)

    def list_price_lists(self, *, limit: int = 100, offset: int = 0) -> tuple[PriceList, ...]:
        rows = self._query(
            "SELECT * FROM price_lists ORDER BY effective_from, price_list_id LIMIT ? OFFSET ?",
            validate_page(limit, offset))
        return tuple(self._price_list_from(row) for row in rows)

    def _refuse_overlapping_active(self, contract: Contract) -> None:
        """One active contract per hospital over any shared day."""
        for other in self.list_contracts(hospital_id=contract.hospital_id,
                                         status=ContractStatus.ACTIVE, limit=1000):
            if other.contract_id == contract.contract_id:
                continue
            starts_before_end = other.ends_on is None or contract.starts_on <= other.ends_on
            ends_after_start = contract.ends_on is None or contract.ends_on >= other.starts_on
            if starts_before_end and ends_after_start:
                block(f"hospital {contract.hospital_id} already has active contract"
                      f" {other.contract_id} covering those dates", "active_contract_exists")

    def create_contract(self, contract: Contract, *, actor: str) -> Contract:
        checked = validate_contract(contract)
        if checked.status not in (ContractStatus.DRAFT, ContractStatus.ACTIVE):
            block("a new contract starts draft or active", "contract_must_start_draft_or_active")
        with self._write(actor) as creator:
            self._hospitals.get_hospital(checked.hospital_id)
            self.get_price_list(checked.price_list_id)
            self._require_new("contracts", checked.contract_id, "duplicate_contract")
            if checked.status is ContractStatus.ACTIVE:
                self._refuse_overlapping_active(checked)
            self._insert("contracts", checked)
            detail = (f"{checked.hospital_id} on {checked.price_list_id},"
                      f" {checked.discount_percent}% discount, {checked.tax_percent}% tax,"
                      f" {checked.payment_terms_days} day terms")
            self._audit_event(creator, "contract.create", checked.contract_id, detail)
        return self.get_contract(checked.contract_id)

    def get_contract(self, contract_id: str) -> Contract:
        return self._get("contracts", contract_id, "contract_not_found", Contract)

    def list_contracts(
        self, *, hospital_id: str | None = None, status: ContractStatus | None = None,
        limit: int = 100, offset: int = 0,
    ) -> tuple[Contract, ...]:
        return self._page("contracts", {"hospital_id": hospital_id, "status": status},
                          "starts_on, contract_id", Contract, limit=limit, offset=offset)

    def transition_contract(
        self, contract_id: str, target: ContractStatus, *, actor: str
    ) -> Contract:
        with self._write(actor) as changer:
            current = self.get_contract(contract_id)
            refusal = contract_transition_refusal(current.status, target)
            if refusal is not None:
                block(f"{contract_id}: {current.status.value} -> {target.value}", refusal)
            if target is ContractStatus.ACTIVE:
                self._refuse_overlapping_active(current)
            self._update("contracts", contract_id, {"status": target.value})
            self._audit_event(changer, f"contract.{target.value}", contract_id,
                              f"{current.status.value}->{target.value}")
        return self.get_contract(contract_id)

    def active_contract_for(
        self, hospital_id: str, period_start: date, period_end: date
    ) -> Contract:
        """The active contract covering a period, or a typed refusal."""
        self._hospitals.get_hospital(hospital_id)
        for contract in self.list_contracts(hospital_id=hospital_id,
                                            status=ContractStatus.ACTIVE, limit=1000):
            if contract.covers(period_start, period_end):
                return contract
        return block(f"hospital {hospital_id} has no active contract covering"
                     f" {period_start.isoformat()}..{period_end.isoformat()}",
                     "no_active_contract")
