"""Billing domain: minor-unit money, price lists, contracts."""

from __future__ import annotations

from datetime import date

from conftest import refused
from veinline.billing import (
    Contract,
    ContractStatus,
    PriceList,
    PriceListItem,
    contract_transition_refusal,
    format_money,
    percent_of,
    validate_contract,
    validate_price_list,
)
from veinline.blood import ComponentType


def price_list(**overrides: object) -> PriceList:
    fields: dict[str, object] = {
        "price_list_id": "PL-2027", "effective_from": date(2027, 1, 1),
        "items": (PriceListItem(ComponentType.RED_CELLS, 18_250),
                  PriceListItem(ComponentType.PLASMA, 6_400)),
        "irradiated_surcharge_minor": 1_150, "washed_surcharge_minor": 2_300,
        "emergency_delivery_fee_minor": 7_500}
    fields.update(overrides)
    return PriceList(**fields)  # type: ignore[arg-type]


def contract(**overrides: object) -> Contract:
    fields: dict[str, object] = {
        "contract_id": "CON-1", "hospital_id": "H-1", "price_list_id": "PL-2027",
        "discount_percent": 10, "tax_percent": 20, "payment_terms_days": 30,
        "starts_on": date(2027, 1, 1)}
    fields.update(overrides)
    return Contract(**fields)  # type: ignore[arg-type]


def test_percent_of_rounds_half_up_in_minor_units() -> None:
    assert percent_of(10_005, 10) == 1_001  # 1000.5 rounds up
    assert percent_of(10_004, 10) == 1_000
    assert percent_of(-10_005, 10) == -1_001
    assert percent_of(0, 20) == 0


def test_format_money() -> None:
    assert format_money(18_250) == "182.50"
    assert format_money(5) == "0.05"
    assert format_money(-1_205) == "-12.05"
    assert format_money(0) == "0.00"


def test_price_list_validation_and_lookup() -> None:
    checked = validate_price_list(price_list(notes="  tariff  "))
    assert checked.notes == "tariff"
    assert checked.price_for(ComponentType.PLASMA) == 6_400
    refused("component_not_priced", lambda: checked.price_for(ComponentType.PLATELETS))
    refused("price_list_without_items", lambda: validate_price_list(price_list(items=())))
    duplicate = (PriceListItem(ComponentType.PLASMA, 1), PriceListItem(ComponentType.PLASMA, 2))
    refused("duplicate_price_item", lambda: validate_price_list(price_list(items=duplicate)))
    refused("unit_price_minor_out_of_range",
            lambda: validate_price_list(price_list(
                items=(PriceListItem(ComponentType.PLASMA, -1),))))
    refused("invalid_irradiated_surcharge_minor",
            lambda: validate_price_list(price_list(irradiated_surcharge_minor=11.5)))
    refused("invalid_washed_surcharge_minor",
            lambda: validate_price_list(price_list(washed_surcharge_minor=True)))


def test_contract_validation_terms_and_coverage() -> None:
    checked = validate_contract(contract(ends_on=date(2027, 12, 31)))
    assert checked.status is ContractStatus.DRAFT
    assert checked.due_date(date(2027, 2, 1)) == date(2027, 3, 3)
    assert checked.covers(date(2027, 1, 1), date(2027, 1, 31))
    assert not checked.covers(date(2026, 12, 1), date(2026, 12, 31))
    assert not checked.covers(date(2027, 12, 1), date(2028, 1, 31))
    assert validate_contract(contract()).covers(date(2030, 1, 1), date(2030, 1, 31))
    refused("contract_end_before_start",
            lambda: validate_contract(contract(ends_on=date(2026, 12, 31))))
    refused("discount_percent_out_of_range",
            lambda: validate_contract(contract(discount_percent=91)))
    refused("tax_percent_out_of_range", lambda: validate_contract(contract(tax_percent=-1)))
    refused("payment_terms_days_out_of_range",
            lambda: validate_contract(contract(payment_terms_days=181)))


def test_contract_transition_guards() -> None:
    assert contract_transition_refusal(ContractStatus.DRAFT, ContractStatus.ACTIVE) is None
    assert contract_transition_refusal(ContractStatus.ACTIVE, ContractStatus.EXPIRED) is None
    assert contract_transition_refusal(ContractStatus.EXPIRED, ContractStatus.TERMINATED) is None
    assert contract_transition_refusal(ContractStatus.DRAFT, ContractStatus.EXPIRED) \
        == "contract_transition_forbidden"
    assert contract_transition_refusal(ContractStatus.TERMINATED, ContractStatus.ACTIVE) \
        == "contract_transition_forbidden"
    assert contract_transition_refusal(ContractStatus.ACTIVE, ContractStatus.ACTIVE) \
        == "contract_status_unchanged"
