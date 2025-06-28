"""Billing CLI: exact minor-unit payloads and exit codes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from billing_helpers import issue_and_return, issue_emergency_units
from conftest import ACTOR, cli_json, cli_text
from veinline.store import Store


def seeded_db(db: Path) -> Path:
    """Database with H-1, an emergency issue, and U-2 returned."""
    with Store(db) as store:
        issue_and_return(store)
    return db


def add_tariff_and_contract(db: Path) -> None:
    tariff = cli_json(db, 0, "--actor", ACTOR, "billing", "price-list-add", "--id", "PL-2026",
                      "--effective-from", "2026-12-01", "--price", "red_cells:18250",
                      "--price", "plasma:6400", "--irradiated-surcharge-minor", "1150",
                      "--washed-surcharge-minor", "2300",
                      "--emergency-delivery-fee-minor", "7500")
    price_list: dict[str, Any] = tariff["price_list"]  # type: ignore[assignment]
    assert price_list["emergency_delivery_fee_minor"] == 7_500
    assert {"component_type": "red_cells", "unit_price_minor": 18_250} in price_list["items"]
    contract = cli_json(db, 0, "--actor", ACTOR, "billing", "contract-add", "--id", "CON-1",
                        "--hospital", "H-1", "--price-list", "PL-2026",
                        "--discount-percent", "10", "--tax-percent", "20",
                        "--payment-terms-days", "30", "--starts-on", "2026-12-01")
    assert contract["contract"]["status"] == "active"  # type: ignore[index]


def generate(db: Path, expect: int = 0, invoice_id: str = "INV-1") -> dict[str, Any]:
    return cli_json(db, expect, "--actor", ACTOR, "billing", "invoice-generate",
                    "--hospital", "H-1", "--period-start", "2026-12-01",
                    "--period-end", "2026-12-31", "--id", invoice_id)


@pytest.fixture(name="invoiced_db")
def invoiced_db_fixture(db: Path) -> Path:
    seeded_db(db)
    add_tariff_and_contract(db)
    generate(db)
    return db


def test_billing_flow_exact_totals(db: Path) -> None:
    seeded_db(db)
    assert generate(db, expect=1)["error"] == "no_active_contract"
    add_tariff_and_contract(db)
    assert cli_json(db, 0, "billing", "price-lists")["count"] == 1
    contracts = cli_json(db, 0, "billing", "contracts", "--hospital", "H-1",
                         "--status", "active")
    assert contracts["count"] == 1
    payload = generate(db)
    invoice = payload["invoice"]
    assert invoice["status"] == "draft"
    assert (invoice["subtotal_minor"], invoice["discount_minor"]) == (29_200, 2_920)
    assert (invoice["tax_minor"], invoice["total_minor"]) == (5_256, 31_536)
    assert payload["credit_note"]["credit_note_id"] == "INV-1-CN"
    assert payload["credit_note"]["credited_minor"] == 18_250
    summary = {(item["line_kind"], item["total_quantity"], item["total_amount_minor"])
               for item in payload["summary"]}
    assert ("component", 2, 36_500) in summary
    assert ("credit", -1, -18_250) in summary
    text = cli_text(db, 0, "billing", "invoices", "--hospital", "H-1")
    assert "INV-1" in text and "total 315.36" in text


def test_invoice_lifecycle_overdue_and_statement(invoiced_db: Path) -> None:
    issued = cli_json(invoiced_db, 0, "--actor", ACTOR, "billing", "invoice-issue", "INV-1",
                      "--on", "2027-01-05")
    assert issued["invoice"]["due_date"] == "2027-02-04"
    assert cli_json(invoiced_db, 0, "billing", "overdue", "--on", "2027-02-04")["count"] == 0
    overdue = cli_json(invoiced_db, 1, "billing", "overdue", "--on", "2027-02-05")
    assert overdue["count"] == 1 and overdue["total_minor"] == 31_536
    statement = cli_json(invoiced_db, 0, "billing", "statement", "H-1", "--on", "2027-02-05")
    assert statement["balance_minor"] == 31_536
    assert statement["overdue_minor"] == 31_536
    assert statement["credited_minor"] == 18_250
    paid = cli_json(invoiced_db, 0, "--actor", ACTOR, "billing", "invoice-pay", "INV-1",
                    "--on", "2027-02-10")
    assert paid["invoice"]["status"] == "paid"
    assert paid["invoice"]["paid_on"] == "2027-02-10"
    settled = cli_json(invoiced_db, 0, "billing", "statement", "H-1", "--on", "2027-02-11")
    assert settled["balance_minor"] == 0 and settled["paid_minor"] == 31_536
    refused = cli_json(invoiced_db, 1, "--actor", ACTOR, "billing", "invoice-cancel", "INV-1")
    assert refused["error"] == "invoice_transition_forbidden"


def test_billing_refusal_exit_codes(invoiced_db: Path) -> None:
    double = generate(invoiced_db, expect=1, invoice_id="INV-2")
    assert double["error"] == "double_invoice"
    bad_price = cli_json(invoiced_db, 2, "--actor", ACTOR, "billing", "price-list-add",
                         "--id", "PL-2", "--effective-from", "2027-01-01",
                         "--price", "red_cells:182.50")
    assert bad_price["error"] == "invalid_price"
    unknown = cli_json(invoiced_db, 2, "--actor", ACTOR, "billing", "price-list-add",
                       "--id", "PL-3", "--effective-from", "2027-01-01", "--price", "serum:100")
    assert unknown["error"] == "unknown_component_type"
    no_actor = cli_json(invoiced_db, 2, "billing", "invoice-generate", "--hospital", "H-1",
                        "--period-start", "2027-01-01", "--period-end", "2027-01-31")
    assert no_actor["error"] == "blank_actor"
    bad_date = cli_json(invoiced_db, 2, "billing", "overdue", "--on", "05-02-2027")
    assert bad_date["error"] == "bad_date"
    missing = cli_json(invoiced_db, 1, "billing", "statement", "H-404")
    assert missing["error"] == "hospital_not_found"


def test_cancel_then_rebill_via_cli(invoiced_db: Path) -> None:
    cancelled = cli_json(invoiced_db, 0, "--actor", ACTOR, "billing", "invoice-cancel",
                         "INV-1", "--on", "2027-01-05")
    assert cancelled["invoice"]["status"] == "cancelled"
    rebilled = generate(invoiced_db, invoice_id="INV-2")
    assert rebilled["invoice"]["total_minor"] == 31_536
    text = cli_text(invoiced_db, 0, "billing", "statement", "H-1", "--on", "2027-01-06")
    assert "balance 0.00" in text and "draft 315.36" in text


def test_invoice_without_returns_has_no_credit_note(db: Path) -> None:
    with Store(db) as seeded_store:
        issue_emergency_units(seeded_store)  # both units stay at the hospital
    add_tariff_and_contract(db)
    generated = generate(db)
    invoice = generated["invoice"]
    assert generated["credit_note"] is None
    # 2 x 18250 components + 1150 irradiated + 2300 washed + 7500 emergency.
    assert (invoice["subtotal_minor"], invoice["discount_minor"]) == (47_450, 4_745)
    assert (invoice["tax_minor"], invoice["total_minor"]) == (8_541, 51_246)
    listing = cli_text(db, 0, "billing", "invoices", "--hospital", "H-1")
    assert "INV-1\tH-1\tdraft" in listing and "total 512.46" in listing
    issued_text = cli_text(db, 0, "--actor", ACTOR, "billing", "invoice-issue", "INV-1",
                           "--on", "2027-01-05")
    assert "credit note" not in issued_text
    assert "subtotal 474.50\tdiscount 47.45\ttax 85.41\ttotal 512.46" in issued_text
