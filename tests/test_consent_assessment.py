"""Consent assessment: statuses, exact coverage, re-consent triggers."""

from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction

from veinline import consent as co

ON = date(2026, 12, 26)
S = co.ConsentScope


def grant(scope: co.ConsentScope, grant_id: str = "CG-1", on: date = ON) -> co.ConsentGrant:
    return co.make_grant(grant_id, "D-1", scope, granted_on=on, actor="nurse-1")


def required() -> list[co.ConsentGrant]:
    return [grant(S.TESTING, "CG-T"), grant(S.DONATION, "CG-D"),
            grant(S.CONTACT_EMAIL, "CG-E")]


def test_no_consent_is_a_full_gap() -> None:
    judged = co.assess_consent("D-1", [], [], as_of=ON)
    assert judged.required_coverage == Fraction(0, 1)
    assert judged.scope_coverage == Fraction(0, 1)
    assert judged.coverage_gaps == ("donation_missing", "testing_missing",
                                     "contact_channel_missing")
    assert judged.coverage_gap and not judged.can_donate
    assert judged.reconsent_triggers == ("initial_consent_required",
                                         "contact_channel_required")
    assert judged.scope(S.RESEARCH).reconsent_trigger is None  # optional silence


def test_required_consent_covers_exactly() -> None:
    judged = co.assess_consent("D-1", required(), [], as_of=ON)
    assert judged.required_coverage == Fraction(1, 1)
    assert judged.scope_coverage == Fraction(3, 8)
    assert judged.coverage_gaps == () and judged.can_donate
    assert judged.contact_channels == (S.CONTACT_EMAIL,)
    assert judged.reconsent_triggers == ()
    assert judged.scope(S.DONATION).days_to_expiry == 1095


def test_partial_coverage_is_an_exact_fraction() -> None:
    judged = co.assess_consent("D-1", [grant(S.TESTING), grant(S.CONTACT_SMS, "CG-S")],
                               [], as_of=ON)
    assert judged.required_coverage == Fraction(2, 3)
    assert judged.scope_coverage == Fraction(1, 4)
    assert judged.coverage_gaps == ("donation_missing",)


def test_expiry_boundary_and_renewal_window() -> None:
    grants = required()
    expires = grant(S.CONTACT_EMAIL).expires_on
    soon = co.assess_consent("D-1", grants, [], as_of=expires - timedelta(days=90))
    assert soon.scope(S.CONTACT_EMAIL).status is co.ConsentStatus.EXPIRING_SOON
    assert soon.scope(S.CONTACT_EMAIL).covered
    assert "renewal_window_open" in soon.reconsent_triggers
    before = co.assess_consent("D-1", grants, [], as_of=expires - timedelta(days=91))
    assert before.scope(S.CONTACT_EMAIL).status is co.ConsentStatus.ACTIVE
    dead = co.assess_consent("D-1", grants, [], as_of=expires)
    assert dead.scope(S.CONTACT_EMAIL).status is co.ConsentStatus.EXPIRED
    assert dead.scope(S.CONTACT_EMAIL).days_to_expiry == 0
    assert dead.coverage_gaps == ("contact_channel_missing",)
    assert "renewal_after_expiry" in dead.reconsent_triggers


def test_superseded_form_needs_reconsent_before_expiry() -> None:
    old = co.ConsentGrant("CG-OLD", "D-1", S.DONATION, 3, co.ConsentMethod.PAPER,
                          date(2025, 6, 1), date(2028, 5, 31), "nurse-1")
    judged = co.assess_consent("D-1", [grant(S.TESTING, "CG-T"), old], [], as_of=ON)
    standing = judged.scope(S.DONATION)
    assert standing.status is co.ConsentStatus.SUPERSEDED_FORM and not standing.covered
    assert standing.reconsent_trigger == "form_version_superseded"
    assert co.grant_refusal(standing) is None  # re-grant on v4 is due


def test_withdrawn_testing_suspends_donation() -> None:
    withdrawal = co.ConsentWithdrawal("CW-1", "CG-T", "D-1", S.TESTING,
                                      date(2027, 1, 10), "donor request", "nurse-1")
    judged = co.assess_consent("D-1", required(), [withdrawal], as_of=date(2027, 1, 10))
    assert judged.scope(S.TESTING).status is co.ConsentStatus.WITHDRAWN
    assert judged.scope(S.DONATION).status is co.ConsentStatus.SUSPENDED
    assert judged.scope(S.DONATION).reconsent_trigger == "prerequisite_consent_missing"
    assert judged.required_coverage == Fraction(1, 3)  # contact only
    assert judged.coverage_gaps == ("donation_suspended", "testing_withdrawn")
    assert "reconsent_after_withdrawal" in judged.reconsent_triggers
    # Before the withdrawal date the same records judge covered.
    earlier = co.assess_consent("D-1", required(), [withdrawal], as_of=date(2027, 1, 9))
    assert earlier.required_coverage == Fraction(1, 1)


def test_latest_grant_wins_and_future_grants_do_not_count() -> None:
    renewal = grant(S.CONTACT_EMAIL, "CG-E2", on=date(2028, 11, 1))
    judged = co.assess_consent("D-1", [*required(), renewal], [], as_of=date(2028, 11, 2))
    standing = judged.scope(S.CONTACT_EMAIL)
    assert standing.grant is not None and standing.grant.grant_id == "CG-E2"
    future = co.assess_consent("D-1", [renewal], [], as_of=ON)
    assert future.scope(S.CONTACT_EMAIL).status is co.ConsentStatus.MISSING


def test_grant_refusal_only_for_live_grants() -> None:
    judged = co.assess_consent("D-1", required(), [], as_of=ON)
    assert co.grant_refusal(judged.scope(S.DONATION)) == "duplicate_active_consent"
    assert co.grant_refusal(judged.scope(S.RESEARCH)) is None
