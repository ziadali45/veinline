"""Withdrawal effects per scope and withdrawal validation, exact."""

from __future__ import annotations

from datetime import date

from conftest import refused
from veinline import consent as co

GRANTED = date(2026, 12, 26)

def test_withdrawal_effects_exact_per_scope() -> None:
    assert co.withdrawal_effects(co.ConsentScope.DONATION) == (
        "stop_future_donations", "cancel_pending_appointments",
        "quarantine_unissued_components_for_review")
    assert co.withdrawal_effects(co.ConsentScope.TESTING) == (
        "stop_non_mandatory_testing", "suspend_donation_consent",
        "block_component_release_pending_review", "retain_mandatory_safety_results")
    assert co.withdrawal_effects(co.ConsentScope.RESEARCH) == (
        "stop_new_research_use", "exclude_from_future_extracts",
        "anonymised_aggregates_retained")
    assert co.withdrawal_effects(co.ConsentScope.DATA_SHARING) == (
        "stop_external_sharing", "revoke_pending_extracts",
        "shared_anonymised_data_retained")
    for channel in ("email", "sms", "phone", "post"):
        scope = co.ConsentScope.parse(f"contact_{channel}")
        assert co.withdrawal_effects(scope) == (f"stop_{channel}_recruitment",
                                             "safety_notice_by_letter_retained")


def test_withdrawal_must_name_its_grant() -> None:
    grant = co.make_grant("CG-1", "D-1", co.ConsentScope.RESEARCH, granted_on=GRANTED, actor="n")
    good = co.ConsentWithdrawal("CW-1", "CG-1", "D-1", co.ConsentScope.RESEARCH,
                             date(2027, 2, 1), "donor request", "nurse-1")
    assert co.validate_withdrawal(good, grant).effects[0] == "stop_new_research_use"
    refused("withdrawal_scope_mismatch", lambda: co.validate_withdrawal(
        co.ConsentWithdrawal("CW-2", "CG-1", "D-1", co.ConsentScope.DONATION,
                          date(2027, 2, 1), "x", "n"), grant))
    refused("withdrawal_before_grant", lambda: co.validate_withdrawal(
        co.ConsentWithdrawal("CW-3", "CG-1", "D-1", co.ConsentScope.RESEARCH,
                          date(2026, 12, 25), "x", "n"), grant))
    refused("blank_reason", lambda: co.validate_withdrawal(
        co.ConsentWithdrawal("CW-4", "CG-1", "D-1", co.ConsentScope.RESEARCH,
                          date(2027, 2, 1), " ", "n"), grant))
