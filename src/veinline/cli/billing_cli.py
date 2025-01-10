"""Billing commands: price lists, contracts, invoices, statements.

Money flags and payload fields are integer minor units throughout;
text output renders them as major.minor. ``overdue`` prints its full
report and exits 1 while anything is past due, a double-invoice
refusal exits 1, and unusable input exits 2.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import date
from typing import TextIO

from veinline.billing import (
    BillingTerms,
    Contract,
    Invoice,
    PriceList,
    PriceListItem,
    format_money,
    parse_contract_status,
    parse_invoice_status,
    summarise_lines,
)
from veinline.billing_store import BillingStore, InvoiceDetail
from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_notes_argument,
    add_page_arguments,
    emit,
    emit_listing,
    emit_record,
    emit_records,
    log,
)
from veinline.failures import reject
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_date_or_none, utc_now


def _price_list_line(price_list: PriceList) -> str:
    prices = ", ".join(f"{item.component_type.value} {format_money(item.unit_price_minor)}"
                       for item in price_list.items)
    return (f"{price_list.price_list_id}\teffective {price_list.effective_from.isoformat()}"
            f"\t{prices}\tirradiated {format_money(price_list.irradiated_surcharge_minor)}"
            f"\twashed {format_money(price_list.washed_surcharge_minor)}"
            f"\temergency {format_money(price_list.emergency_delivery_fee_minor)}")


def _flat(record: object) -> dict[str, object]:
    """Record payload with nested terms/totals flattened to fields."""
    values = render_values(record)
    for nested in ("terms", "totals"):
        part = values.pop(nested, None)
        if isinstance(part, dict):
            values.update(part)
    return values


def _contract_line(contract: Contract) -> str:
    ends = contract.ends_on.isoformat() if contract.ends_on else "open"
    return (f"{contract.contract_id}\t{contract.hospital_id}\t{contract.price_list_id}"
            f"\t{contract.status.value}\t{contract.terms.discount_percent}% discount"
            f"\t{contract.terms.tax_percent}% tax"
            f"\t{contract.terms.payment_terms_days} day terms"
            f"\t{contract.starts_on.isoformat()}..{ends}")


def _invoice_line(invoice: Invoice) -> str:
    due = invoice.due_date.isoformat() if invoice.due_date else "-"
    return (f"{invoice.invoice_id}\t{invoice.hospital_id}\t{invoice.status.value}"
            f"\t{invoice.period_start.isoformat()}..{invoice.period_end.isoformat()}"
            f"\ttotal {format_money(invoice.total_minor)}\tdue {due}")


def _emit_invoice(args: argparse.Namespace, detail: InvoiceDetail, out: TextIO) -> int:
    invoice = detail.invoice
    payload: dict[str, object] = {"invoice": _flat(invoice),
        "lines": [render_values(line) for line in detail.lines],
        "summary": [render_values(item) for item in summarise_lines(detail.lines)],
        "credit_note": render_values(detail.credit_note) if detail.credit_note else None}
    text_lines = [_invoice_line(invoice),
                  f"subtotal {format_money(invoice.totals.subtotal_minor)}"
                  f"\tdiscount {format_money(invoice.totals.discount_minor)}"
                  f"\ttax {format_money(invoice.totals.tax_minor)}"
                  f"\ttotal {format_money(invoice.total_minor)}"]
    text_lines += [f"{line.kind.value}\t{line.description}\tx{line.quantity}"
                   f"\t{format_money(line.amount_minor)}" for line in detail.lines]
    if detail.credit_note:
        text_lines.append(f"credit note {detail.credit_note.credit_note_id}"
                          f"\t{format_money(detail.credit_note.credited_minor)} credited")
    emit(args, payload, "\n".join(text_lines), out)
    return 0


def _register_catalogue(commands: SubParsers) -> None:
    add = commands.add_parser("price-list-add", help="add a price list (minor units)")
    add.add_argument("--id", required=True, help="unique price list identifier")
    add.add_argument("--effective-from", required=True, help="effective date, YYYY-MM-DD")
    add.add_argument("--price", action="append", required=True,
                     help="component:minor-units, repeatable, e.g. red_cells:18250")
    add.add_argument("--irradiated-surcharge-minor", type=int, default=0)
    add.add_argument("--washed-surcharge-minor", type=int, default=0)
    add.add_argument("--emergency-delivery-fee-minor", type=int, default=0)
    listing = commands.add_parser("price-lists", help="list price lists")
    add_page_arguments(listing)
    contract = commands.add_parser("contract-add", help="add a hospital contract")
    contract.add_argument("--id", required=True, help="unique contract identifier")
    contract.add_argument("--hospital", required=True)
    contract.add_argument("--price-list", required=True)
    contract.add_argument("--discount-percent", type=int, default=0)
    contract.add_argument("--tax-percent", type=int, default=0)
    contract.add_argument("--payment-terms-days", type=int, default=30)
    contract.add_argument("--starts-on", required=True, help="start date, YYYY-MM-DD")
    contract.add_argument("--ends-on", default=None, help="end date, YYYY-MM-DD")
    contract.add_argument("--status", default="active", help="draft or active")
    add_notes_argument(contract)
    contracts = commands.add_parser("contracts", help="list hospital contracts")
    contracts.add_argument("--hospital", default=None)
    contracts.add_argument("--status", default=None,
                           help="draft, active, expired, or terminated")
    add_page_arguments(contracts)


def _register_invoices(commands: SubParsers) -> None:
    generate = commands.add_parser("invoice-generate",
                                   help="invoice a hospital for a period")
    generate.add_argument("--hospital", required=True)
    generate.add_argument("--period-start", required=True, help="YYYY-MM-DD")
    generate.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    generate.add_argument("--id", default=None, help="invoice identifier (derived if omitted)")
    add_notes_argument(generate)
    for name, help_text in (("invoice-issue", "issue a draft invoice"),
                            ("invoice-pay", "record an invoice paid"),
                            ("invoice-cancel", "cancel a draft or issued invoice")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("invoice_id")
        command.add_argument("--on", default=None, help="effective date, YYYY-MM-DD")
    invoices = commands.add_parser("invoices", help="list invoices")
    invoices.add_argument("--hospital", default=None)
    invoices.add_argument("--status", default=None,
                          help="draft, issued, paid, overdue, or cancelled")
    add_page_arguments(invoices)
    statement = commands.add_parser("statement", help="hospital statement and balance")
    statement.add_argument("hospital_id")
    statement.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    overdue = commands.add_parser("overdue", help="invoices past due (exit 1 if any)")
    overdue.add_argument("--hospital", default=None)
    overdue.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    add_page_arguments(overdue)


def register(sub: SubParsers) -> None:
    billing = sub.add_parser("billing", help="price lists, contracts, invoices, statements")
    commands = billing.add_subparsers(dest="billing_command", required=True)
    _register_catalogue(commands)
    _register_invoices(commands)


def _parse_price(text: str) -> PriceListItem:
    component, separator, amount = text.partition(":")
    if not separator or not amount.strip().lstrip("-").isdigit():
        reject(f"price {text!r} must be component:minor-units", "invalid_price")
    return PriceListItem.parse(component.strip(), int(amount))


def _price_list_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    new_tariff = PriceList(
        args.id, parse_date(args.effective_from, "effective-from"),
        tuple(_parse_price(text) for text in args.price),
        irradiated_surcharge_minor=args.irradiated_surcharge_minor,
        washed_surcharge_minor=args.washed_surcharge_minor,
        emergency_delivery_fee_minor=args.emergency_delivery_fee_minor)
    created = BillingStore(store).create_price_list(new_tariff, actor=args.actor)
    emit_record(args, "price_list", created, _price_list_line(created), out)
    return 0


def _price_lists(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = BillingStore(store).list_price_lists(limit=args.limit, offset=args.offset)
    emit_records(args, "price_lists", listed, _price_list_line, "no price lists found", out=out)
    return 0


def _contract_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    terms = BillingTerms(args.discount_percent, args.tax_percent, args.payment_terms_days)
    contract = Contract(
        args.id, args.hospital, args.price_list, terms,
        parse_date(args.starts_on, "starts-on"),
        ends_on=parse_date_or_none(args.ends_on, "ends-on"),
        status=parse_contract_status(args.status), notes=args.notes)
    created = BillingStore(store).create_contract(contract, actor=args.actor)
    emit(args, {"contract": _flat(created)}, _contract_line(created), out)
    return 0


def _contracts(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = BillingStore(store).list_contracts(
        hospital_id=args.hospital, limit=args.limit, offset=args.offset,
        status=parse_contract_status(args.status) if args.status else None)
    emit_listing(args, "contracts", [_flat(item) for item in listed],
                 [_contract_line(item) for item in listed], "no contracts found", out=out)
    return 0


def _invoice_generate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    detail = BillingStore(store).generate_invoice(
        args.hospital, parse_date(args.period_start, "period-start"),
        parse_date(args.period_end, "period-end"), actor=args.actor,
        invoice_id=args.id, notes=args.notes)
    log.info("billing.invoice_generated", invoice_id=detail.invoice.invoice_id,
             hospital_id=args.hospital, total_minor=detail.invoice.total_minor)
    return _emit_invoice(args, detail, out)


Handler = Callable[[argparse.Namespace, Store, TextIO], int]


def _invoice_transition(target: str) -> Handler:
    def handler(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        detail = BillingStore(store).transition_invoice(
            args.invoice_id, parse_invoice_status(target), actor=args.actor,
            on=parse_date_or_none(args.on, "on"))
        return _emit_invoice(args, detail, out)

    return handler


def _invoices(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = BillingStore(store).list_invoices(
        status=parse_invoice_status(args.status) if args.status else None,
        hospital_id=args.hospital, limit=args.limit, offset=args.offset)
    emit_listing(args, "invoices", [_flat(item) for item in listed],
                 [_invoice_line(item) for item in listed], "no invoices found", out=out)
    return 0


def _on_date(args: argparse.Namespace) -> date:
    return parse_date_or_none(args.on, "on") or utc_now().date()


def _statement(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    statement = BillingStore(store).statement(args.hospital_id, as_of=_on_date(args))
    payload: dict[str, object] = {"hospital_id": statement.customer_id,
        "as_of": statement.as_of.isoformat(),
        "balance_minor": statement.balance_minor, "overdue_minor": statement.overdue_minor,
        "paid_minor": statement.paid_minor, "draft_minor": statement.draft_minor,
        "credited_minor": statement.credits_minor,
        "invoices": [_flat(invoice) for invoice in statement.invoices]}
    lines = [f"statement {statement.customer_id} as of {statement.as_of.isoformat()}",
             f"balance {format_money(statement.balance_minor)}"
             f"\toverdue {format_money(statement.overdue_minor)}"
             f"\tpaid {format_money(statement.paid_minor)}"
             f"\tdraft {format_money(statement.draft_minor)}"
             f"\tcredited {format_money(statement.credits_minor)}"]
    lines += [_invoice_line(invoice) for invoice in statement.invoices]
    emit(args, payload, "\n".join(lines), out)
    return 0


def _overdue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = _on_date(args)
    listed = BillingStore(store).overdue_invoices(
        on, hospital_id=args.hospital, limit=args.limit, offset=args.offset)
    payload: dict[str, object] = {"on": on.isoformat(), "count": len(listed),
        "total_minor": sum(invoice.total_minor for invoice in listed),
        "invoices": [_flat(invoice) for invoice in listed]}
    lines = [_invoice_line(invoice) for invoice in listed]
    emit(args, payload, "\n".join(lines) or f"no invoices overdue on {on.isoformat()}", out)
    return 1 if listed else 0


_HANDLERS = {
    "price-list-add": _price_list_add, "price-lists": _price_lists,
    "contract-add": _contract_add, "contracts": _contracts,
    "invoice-generate": _invoice_generate,
    "invoice-issue": _invoice_transition("issued"),
    "invoice-pay": _invoice_transition("paid"),
    "invoice-cancel": _invoice_transition("cancelled"),
    "invoices": _invoices, "statement": _statement, "overdue": _overdue}


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    return _HANDLERS[args.billing_command](args, store, out)


AREA = DbArea("billing", register, run)
