"""Domain: completions, spare-part stock, contract compliance."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction

import pytest

from conftest import refused
from maintenance_helpers import AT, ON, make_breakdown, make_contract, make_part, make_schedule
from veinline.equipment import CheckOutcome, EquipmentKind
from veinline.maintenance import (
    ContractState,
    MaintenanceCompletion,
    SparePartUse,
    StockState,
    contract_compliance,
    validate_completion,
    validate_contract,
    validate_part_use,
    validate_spare_part,
)


def completion(outcome: CheckOutcome, next_due: date) -> MaintenanceCompletion:
    return MaintenanceCompletion("CMP-1", "SCH-1", "EQ-1", make_schedule().task_kind,
                                 ON, outcome, next_due, "engineer-1")


def test_completion_pass_rederives_and_fail_keeps_due() -> None:
    schedule = make_schedule()
    passed = validate_completion(completion(CheckOutcome.PASS, date(2027, 1, 23)),
                                 schedule, EquipmentKind.ANALYSER)
    assert passed.next_due_on == date(2027, 1, 23)
    failed = validate_completion(completion(CheckOutcome.FAIL, schedule.next_due_on),
                                 schedule, EquipmentKind.ANALYSER)
    assert failed.next_due_on == schedule.next_due_on
    refused("next_due_not_derived", lambda: validate_completion(
        completion(CheckOutcome.PASS, ON), schedule, EquipmentKind.ANALYSER))
    refused("completion_schedule_mismatch", lambda: validate_completion(
        replace(completion(CheckOutcome.PASS, date(2027, 1, 23)), equipment_id="EQ-2"),
        schedule, EquipmentKind.ANALYSER))
    refused("completed_before_last_done", lambda: validate_completion(
        replace(completion(CheckOutcome.PASS, date(2026, 12, 20)),
                completed_on=date(2026, 11, 20)), schedule, EquipmentKind.ANALYSER))


@pytest.mark.parametrize(("quantity", "state", "suggested"), [
    (0, StockState.OUT, 5), (2, StockState.LOW, 3), (3, StockState.OK, 0)])
def test_spare_part_stock_state_and_suggested_order(quantity: int, state: StockState,
                                                    suggested: int) -> None:
    part = validate_spare_part(make_part(quantity=quantity))
    assert part.stock_state is state
    assert part.suggested_order == suggested
    assert part.stock_value_minor == quantity * 4500


def test_spare_part_and_use_validation() -> None:
    refused("quantity_on_hand_out_of_range",
            lambda: validate_spare_part(make_part(quantity=-1)))
    refused("lead_time_days_out_of_range", lambda: validate_spare_part(
        replace(make_part(), lead_time_days=366)))
    use = SparePartUse("USE-1", "PART-1", "BRK-1", 1, AT, "engineer-1")
    assert validate_part_use(use).quantity == 1
    refused("quantity_out_of_range", lambda: validate_part_use(replace(use, quantity=0)))


def test_contract_state_boundaries() -> None:
    contract = validate_contract(make_contract())
    assert contract.state(date(2025, 12, 31)) is ContractState.NOT_STARTED
    assert contract.state(date(2026, 11, 30)) is ContractState.ACTIVE
    assert contract.state(date(2026, 12, 1)) is ContractState.EXPIRING
    assert contract.state(date(2027, 1, 1)) is ContractState.EXPIRED
    assert contract.covers(date(2026, 12, 31)) and not contract.covers(date(2027, 1, 1))
    refused("contract_end_not_after_start", lambda: validate_contract(
        replace(contract, ends_on=contract.starts_on)))
    refused("response_hours_out_of_range", lambda: validate_contract(
        replace(contract, response_hours=0)))


def test_contract_compliance_exact_response_and_visits() -> None:
    contract = make_contract()
    rows = (make_breakdown(reported_at=AT - timedelta(days=2), responded_minutes=240),
            make_breakdown("BRK-2", reported_at=AT - timedelta(days=1),
                           responded_minutes=241),
            make_breakdown("BRK-3", equipment_id="EQ-2"),
            make_breakdown("BRK-4", reported_at=AT + timedelta(days=30),
                           responded_minutes=None))
    judged = contract_compliance(contract, rows, completed_visits=4, on=ON)
    assert (judged.breakdowns, judged.response_breaches) == (2, 1)
    assert judged.response_compliance == Fraction(1, 2)
    assert judged.expected_visits == Fraction(4 * 358, 365)
    assert judged.visit_compliance == 1  # capped, extra visit banks nothing
    assert not judged.compliant


def test_contract_compliance_clean_and_not_started() -> None:
    contract = make_contract()
    clean = contract_compliance(contract, (make_breakdown(responded_minutes=60),),
                                completed_visits=4, on=ON)
    assert clean.compliant and clean.response_compliance == 1
    early = contract_compliance(contract, (), 0, date(2025, 12, 1))
    assert early.state is ContractState.NOT_STARTED
    assert early.expected_visits == 0 and early.visit_compliance is None
    assert early.response_compliance is None and not early.compliant
    refused("visits_out_of_range", lambda: contract_compliance(contract, (), -1, ON))
