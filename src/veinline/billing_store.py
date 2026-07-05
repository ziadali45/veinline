"""Persistence for hospital contracts and billing.

Invoice generation prices the units actually issued to a hospital in
a period under its active contract's price list. Lines are stored
per unit so a unit can never be charged or credited twice on
non-cancelled invoices; that guard is checked here, inside the same
transaction as the invoice and its audit row.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from veinline.billing import (
    CreditNote,
    Invoice,
    InvoiceLine,
    InvoiceLineKind,
    InvoiceStatus,
    PriceList,
    compute_totals,
    credit_note_for,
    invoice_transition_refusal,
    validate_invoice,
    validate_invoice_line,
)
from veinline.billing_catalogue import BillingCatalogueMixin, _period_text
from veinline.blood import ComponentType
from veinline.failures import block, reject
from veinline.hospital_store import HospitalStore
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import utc_now
from veinline.validation import require_identifier, validate_page

_LINES_JOIN = " JOIN invoices v ON v.invoice_id = l.invoice_id"




@dataclass(frozen=True)
class InvoiceDetail:
    invoice: Invoice
    lines: tuple[InvoiceLine, ...]

    @property
    def credit_note(self) -> CreditNote | None:
        return credit_note_for(self.invoice, self.lines)


@dataclass(frozen=True)
class HospitalStatement:
    """A hospital's invoices and balances in minor units, as of a date.

    ``balance_minor`` is what is owed now (issued/overdue totals);
    drafts are not yet owed and cancelled invoices owe nothing.
    """

    customer_id: str
    as_of: date
    invoices: tuple[Invoice, ...]
    balance_minor: int
    overdue_minor: int
    paid_minor: int
    draft_minor: int
    credits_minor: int


class BillingStore(BillingCatalogueMixin, Repository):
    """Price lists, contracts, and invoices over a shared store."""

    def _already_on_invoice(self, kind: InvoiceLineKind, unit_ids: list[str]) -> list[str]:
        """Units already charged/credited on a non-cancelled invoice."""
        if not unit_ids:
            return []
        marks = ", ".join("?" for _ in unit_ids)
        rows = self._query(
            "SELECT DISTINCT l.unit_id FROM invoice_lines l" + _LINES_JOIN +
            f" WHERE l.kind = ? AND v.status != 'cancelled' AND l.unit_id IN ({marks})"
            " ORDER BY l.unit_id", (kind.value, *unit_ids))
        return [str(row["unit_id"]) for row in rows]

    def _period_rows(
        self, hospital_id: str, start: date, end: date, *, credits: bool
    ) -> list[sqlite3.Row]:
        """Issued units in the period, or accepted returns when crediting."""
        unit_columns = "u.component_type, u.irradiated_at, u.washed_at"
        if credits:
            sql = (f"SELECT r.unit_id, {unit_columns}, iu.issue_id FROM unit_returns r"
                   " JOIN component_units u ON u.unit_id = r.unit_id"
                   " LEFT JOIN issue_units iu ON iu.allocation_id = r.allocation_id"
                   " WHERE r.hospital_id = ? AND r.outcome = 'accepted'"
                   " AND date(r.returned_at) BETWEEN ? AND ? ORDER BY r.returned_at, r.unit_id")
        else:
            sql = (f"SELECT iu.issue_id, iu.unit_id, {unit_columns}, o.urgency FROM issues i"
                   " JOIN issue_units iu ON iu.issue_id = i.issue_id"
                   " JOIN component_units u ON u.unit_id = iu.unit_id"
                   " JOIN hospital_orders o ON o.order_id = i.order_id"
                   " WHERE i.hospital_id = ? AND date(i.issued_at) BETWEEN ? AND ?"
                   " ORDER BY i.issued_at, iu.issue_id, iu.unit_id")
        return self._query(sql, (hospital_id, start.isoformat(), end.isoformat()))

    def _unit_charges(
        self, tariff: PriceList, row: sqlite3.Row
    ) -> list[tuple[InvoiceLineKind, int, str]]:
        """Charge elements for one unit: component plus processing done."""
        component = ComponentType.parse(str(row["component_type"]))
        charges = [(InvoiceLineKind.COMPONENT, tariff.price_for(component),
                    f"{component.value} unit {row['unit_id']}")]
        if row["irradiated_at"]:
            charges.append((InvoiceLineKind.IRRADIATED, tariff.irradiated_surcharge_minor,
                            f"irradiation of {row['unit_id']}"))
        if row["washed_at"]:
            charges.append((InvoiceLineKind.WASHED, tariff.washed_surcharge_minor,
                            f"washing of {row['unit_id']}"))
        return charges

    def _build_lines(
        self, invoice_id: str, tariff: PriceList,
        charges: list[sqlite3.Row], credits: list[sqlite3.Row],
    ) -> tuple[InvoiceLine, ...]:
        lines: list[InvoiceLine] = []

        def add(kind: InvoiceLineKind, quantity: int, price: int, description: str,
                row: sqlite3.Row | None, *, unit: bool = True) -> None:
            component = (ComponentType.parse(str(row["component_type"]))
                         if row is not None and unit else None)
            lines.append(validate_invoice_line(InvoiceLine(
                line_id=f"{invoice_id}-L{len(lines) + 1}", invoice_id=invoice_id, kind=kind,
                description=description, quantity=quantity, unit_price_minor=price,
                amount_minor=quantity * price, component_type=component,
                issue_id=str(row["issue_id"]) if row is not None and row["issue_id"] else None,
                unit_id=str(row["unit_id"]) if row is not None and unit else None)))

        emergency_issues: dict[str, sqlite3.Row] = {}
        for row in charges:
            for kind, price, description in self._unit_charges(tariff, row):
                add(kind, 1, price, description, row)
            if row["urgency"] == "emergency":
                emergency_issues.setdefault(str(row["issue_id"]), row)
        for issue_id in sorted(emergency_issues):
            add(InvoiceLineKind.EMERGENCY_DELIVERY, 1, tariff.emergency_delivery_fee_minor,
                f"emergency delivery {issue_id}", emergency_issues[issue_id], unit=False)
        for row in credits:
            credited = sum(price for _, price, _ in self._unit_charges(tariff, row))
            add(InvoiceLineKind.CREDIT, -1, credited,
                f"returned unit {row['unit_id']} credited", row)
        return tuple(lines)

    def generate_invoice(
        self, hospital_id: str, period_start: date, period_end: date, *, actor: str,
        invoice_id: str | None = None, notes: str = "",
    ) -> InvoiceDetail:
        """Draft invoice for units issued in the period, returns credited.

        Refuses (exit 1) with no active contract, when any unit in the
        period was already invoiced or credited on a non-cancelled
        invoice, and when the period holds nothing to bill.
        """
        if period_end < period_start:
            reject(f"period {_period_text(period_start, period_end)} ends before it starts",
                   "invoice_period_inverted")
        with self._write(actor) as generator:
            contract = self.active_contract_for(hospital_id, period_start, period_end)
            tariff = self.get_price_list(contract.price_list_id)
            if tariff.effective_from > period_start:
                block(f"price list {tariff.price_list_id} is not effective until"
                      f" {tariff.effective_from.isoformat()}", "price_list_not_effective")
            charges = self._period_rows(hospital_id, period_start, period_end, credits=False)
            credits = self._period_rows(hospital_id, period_start, period_end, credits=True)
            if not charges and not credits:
                block(f"nothing issued or returned for {hospital_id} in"
                      f" {_period_text(period_start, period_end)}", "nothing_to_invoice")
            billed = self._already_on_invoice(
                InvoiceLineKind.COMPONENT, [str(row["unit_id"]) for row in charges])
            if billed:
                block(f"units already invoiced: {', '.join(billed)}", "double_invoice")
            credited = self._already_on_invoice(
                InvoiceLineKind.CREDIT, [str(row["unit_id"]) for row in credits])
            if credited:
                block(f"units already credited: {', '.join(credited)}", "double_credit")
            derived = invoice_id or (f"INV-{hospital_id}-{period_start:%Y%m%d}"
                                     f"-{period_end:%Y%m%d}")
            checked_id = require_identifier(derived, "invoice_id")
            self._require_new("invoices", checked_id, "duplicate_invoice")
            lines = self._build_lines(checked_id, tariff, charges, credits)
            invoice = validate_invoice(Invoice(
                invoice_id=checked_id, hospital_id=hospital_id,
                contract_id=contract.contract_id, period_start=period_start,
                period_end=period_end, terms=contract.terms,
                totals=compute_totals(lines, contract.terms), notes=notes), lines)
            self._insert("invoices", invoice)
            for invoice_line in lines:
                self._insert("invoice_lines", invoice_line)
            detail = (f"{hospital_id} {_period_text(period_start, period_end)}"
                      f" total {invoice.total_minor} minor units"
                      f" ({len(charges)} units, {len(credits)} credits)")
            self._audit_event(generator, "invoice.generate", checked_id, detail)
        return self.get_invoice(checked_id)

    def get_invoice(self, invoice_id: str) -> InvoiceDetail:
        invoice = self._get("invoices", invoice_id, "invoice_not_found", Invoice)
        rows = self._query("SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY line_id",
                           (invoice_id,))
        # Line ids end in -L<seq>; order numerically, not lexically.
        lines = sorted((from_row(InvoiceLine, row) for row in rows),
                       key=lambda line: int(line.line_id.rsplit("-L", 1)[1]))
        return InvoiceDetail(invoice, tuple(lines))

    def list_invoices(self, *, hospital_id: str | None = None,
                      status: InvoiceStatus | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[Invoice, ...]:
        return self._page("invoices", {"hospital_id": hospital_id, "status": status},
                          "period_start, invoice_id", Invoice, limit=limit, offset=offset)

    def transition_invoice(self, invoice_id: str, target: InvoiceStatus, *, actor: str,
                           on: date | None = None) -> InvoiceDetail:
        """Move an invoice through its guarded lifecycle.

        Issuing stamps ``issued_on`` and derives ``due_date`` from the
        snapshotted payment terms; paying stamps ``paid_on``. Marking
        overdue by hand is refused until the due date has passed.
        """
        effective = on or utc_now().date()
        with self._write(actor) as invoice_changer:
            current = self.get_invoice(invoice_id).invoice
            self._guard_transition(invoice_id, current.status.value, target.value,
                                   invoice_transition_refusal(current.status, target))
            changes: dict[str, object] = {"status": target.value}
            if target is InvoiceStatus.ISSUED:
                changes["issued_on"] = effective.isoformat()
                due = current.terms.due_date(effective)
                changes["due_date"] = due.isoformat()
            elif target is InvoiceStatus.PAID:
                if current.issued_on is not None and effective < current.issued_on:
                    reject("paid_on is before the invoice was issued", "payment_before_issue")
                changes["paid_on"] = effective.isoformat()
            elif target is InvoiceStatus.OVERDUE and not current.is_overdue_on(effective):
                block(f"invoice {invoice_id} is not past due on {effective.isoformat()}",
                      "invoice_not_overdue_yet")
            self._update("invoices", invoice_id, changes)
            self._audit_event(invoice_changer, f"invoice.{target.value}", invoice_id,
                              f"{current.status.value}->{target.value} on"
                              f" {effective.isoformat()}")
        return self.get_invoice(invoice_id)

    def overdue_invoices(
        self, on: date, *, hospital_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> tuple[Invoice, ...]:
        """Open invoices past due on ``on`` (stored overdue included)."""
        scope = " AND hospital_id = ?" if hospital_id else ""
        params: tuple[object, ...] = (on.isoformat(),)
        if hospital_id:
            params = (*params, hospital_id)
        return self._query_records(Invoice, "SELECT * FROM invoices WHERE (status = 'overdue'"
                           f" OR (status = 'issued' AND due_date < ?)){scope}"
                           " ORDER BY due_date, invoice_id LIMIT ? OFFSET ?",
                           (*params, *validate_page(limit, offset)))

    def statement(
        self, hospital_id: str, *, as_of: date | None = None, limit: int = 1000
    ) -> HospitalStatement:
        effective = as_of or utc_now().date()
        HospitalStore(self._store).get_hospital(hospital_id)
        invoices = self.list_invoices(hospital_id=hospital_id, limit=limit)
        credited_row = self._query_one(
            "SELECT COALESCE(SUM(-l.amount_minor), 0) AS credited FROM invoice_lines l"
            + _LINES_JOIN +
            " WHERE v.hospital_id = ? AND v.status != 'cancelled' AND l.kind = 'credit'",
            (hospital_id,))

        def total_where(matches: Callable[[Invoice], bool]) -> int:
            return sum(item.total_minor for item in invoices if matches(item))

        return HospitalStatement(
            customer_id=hospital_id, as_of=effective, invoices=invoices,
            balance_minor=total_where(lambda item: item.status.is_open),
            overdue_minor=total_where(lambda item: item.is_overdue_on(effective)),
            paid_minor=total_where(lambda item: item.status is InvoiceStatus.PAID),
            draft_minor=total_where(lambda item: item.status is InvoiceStatus.DRAFT),
            credits_minor=int(credited_row["credited"]) if credited_row else 0)
