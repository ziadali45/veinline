"""Consent persistence: audited grants, withdrawals, exact summary."""

from __future__ import annotations

from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import ACTOR, TODAY, audit_values, make_donor, refused
from veinline import consent as co
from veinline.consent_store import ConsentStore
from veinline.store import Store

AT = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
S = co.ConsentScope


def give(store: Store, scope: co.ConsentScope, grant_id: str,
         donor_id: str = "D-1") -> co.DonorConsent:
    grant = co.make_grant(grant_id, donor_id, scope, granted_on=AT.date(), actor=ACTOR)
    return ConsentStore(store).grant(grant, at=AT, actor=ACTOR)


def covered(store: Store) -> None:
    give(store, S.TESTING, "CG-T")
    give(store, S.DONATION, "CG-D")
    give(store, S.CONTACT_EMAIL, "CG-E")


def test_grant_flow_closes_the_gap_step_by_step(store_with_donor: Store) -> None:
    assert give(store_with_donor, S.TESTING, "CG-T").required_coverage == Fraction(1, 3)
    assert give(store_with_donor, S.DONATION, "CG-D").coverage_gaps == ("contact_channel_missing",)
    judged = give(store_with_donor, S.CONTACT_EMAIL, "CG-E")
    assert judged.required_coverage == Fraction(1, 1) and judged.can_donate
    assert audit_values(store_with_donor, "action")[-3:] == ["consent.grant"] * 3
    assert set(audit_values(store_with_donor, "actor")) == {ACTOR}


def test_grant_refusals(store_with_donor: Store) -> None:
    refused("prerequisite_consent_missing", lambda: give(store_with_donor, S.DONATION, "CG-D"))
    give(store_with_donor, S.TESTING, "CG-T")
    refused("duplicate_active_consent", lambda: give(store_with_donor, S.TESTING, "CG-T2"))
    refused("duplicate_consent_grant", lambda: give(store_with_donor, S.RESEARCH, "CG-T"))
    refused("donor_not_found", lambda: give(store_with_donor, S.TESTING, "CG-X", "D-9"))
    refused("blank_actor", lambda: ConsentStore(store_with_donor).grant(
        co.make_grant("CG-R", "D-1", S.RESEARCH, granted_on=AT.date(), actor=ACTOR),
        at=AT, actor=" "))


def test_withdrawal_effects_and_suspension(store_with_donor: Store) -> None:
    covered(store_with_donor)
    withdrawal, judged = ConsentStore(store_with_donor).withdraw(
        "CW-1", "D-1", S.TESTING, reason="donor request", at=AT, actor=ACTOR)
    assert withdrawal.effects == co.withdrawal_effects(S.TESTING)
    assert judged.scope(S.DONATION).status is co.ConsentStatus.SUSPENDED
    assert judged.required_coverage == Fraction(1, 3)
    assert audit_values(store_with_donor, "action")[-1] == "consent.withdraw"
    detail = str(audit_values(store_with_donor, "detail")[-1])
    assert "suspend_donation_consent" in detail and "testing_withdrawn" in detail
    refused("consent_not_active", lambda: ConsentStore(store_with_donor).withdraw(
        "CW-2", "D-1", S.TESTING, reason="again", at=AT, actor=ACTOR))
    refused("consent_not_active", lambda: ConsentStore(store_with_donor).withdraw(
        "CW-3", "D-1", S.RESEARCH, reason="never granted", at=AT, actor=ACTOR))
    # Re-granting testing restores the suspended donation consent.
    assert give(store_with_donor, S.TESTING, "CG-T2").required_coverage == Fraction(1, 1)


def test_renewal_inside_window_replaces_latest(store_with_donor: Store) -> None:
    give(store_with_donor, S.CONTACT_SMS, "CG-S")
    later = datetime(2028, 11, 1, 9, 0, tzinfo=timezone.utc)  # inside 90-day window
    renewal = co.make_grant("CG-S2", "D-1", S.CONTACT_SMS, granted_on=later.date(), actor=ACTOR)
    judged = ConsentStore(store_with_donor).grant(renewal, at=later, actor=ACTOR)
    standing = judged.scope(S.CONTACT_SMS)
    assert standing.grant is not None and standing.grant.grant_id == "CG-S2"
    assert standing.status is co.ConsentStatus.ACTIVE
    assert standing.days_to_expiry == 730


def test_summary_exact_across_donors(store_with_donor: Store) -> None:
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    covered(store_with_donor)
    give(store_with_donor, S.TESTING, "CG-T2", "D-2")
    summary = ConsentStore(store_with_donor).summary(as_of=date(2026, 12, 26))
    assert summary.donors == 2 and summary.fully_covered_donors == 1
    assert summary.gap_donors == ("D-2",) and summary.coverage_gap
    assert summary.required_coverage == Fraction(2, 3)  # (1 + 1/3) / 2
    assert summary.scope_coverage(S.TESTING) == Fraction(1, 1)
    assert summary.scope_coverage(S.RESEARCH) == Fraction(0, 1)
    assert summary.expiring_soon == ()
    page = ConsentStore(store_with_donor).summary(as_of=date(2026, 12, 26), limit=1, offset=1)
    assert [item.donor_id for item in page.standings] == ["D-2"]


def test_summary_empty_and_bad_page(store: Store) -> None:
    summary = ConsentStore(store).summary(as_of=date(2026, 12, 26))
    assert summary.donors == 0 and summary.required_coverage is None
    assert summary.scope_coverage(S.DONATION) is None and not summary.coverage_gap
    refused("bad_page", lambda: ConsentStore(store).summary(as_of=date(2026, 12, 26), limit=0))
    refused("donor_not_found", lambda: ConsentStore(store).standing("D-9", as_of=TODAY))
