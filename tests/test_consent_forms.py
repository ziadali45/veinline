"""Consent scopes, versioned forms, and withdrawal effects, exact."""

from __future__ import annotations

from datetime import date

from conftest import refused
from veinline import consent as co

GRANTED = date(2026, 12, 26)


def test_scope_catalogue_is_exact() -> None:
    assert [scope.value for scope in co.ConsentScope] == ["donation", "testing", "research",
        "contact_email", "contact_sms", "contact_phone", "contact_post", "data_sharing"]
    assert {s.value for s in co.CONTACT_SCOPES} == {"contact_email", "contact_sms",
                                                  "contact_phone", "contact_post"}
    assert co.REQUIRED_SCOPES == (co.ConsentScope.DONATION, co.ConsentScope.TESTING)
    assert set(co.PREREQUISITES.values()) == {co.ConsentScope.TESTING}
    assert set(co.PREREQUISITES) == {co.ConsentScope.DONATION, co.ConsentScope.RESEARCH,
                                  co.ConsentScope.DATA_SHARING}
    assert co.ConsentScope.CONTACT_SMS.is_contact and not co.ConsentScope.RESEARCH.is_contact


def test_current_forms_versions_and_validity() -> None:
    assert set(co.CURRENT_FORMS) == set(co.ConsentScope)
    forms = {s: (f.version, f.validity_days) for s, f in co.CURRENT_FORMS.items()}
    assert forms[co.ConsentScope.DONATION] == forms[co.ConsentScope.TESTING] == (4, 1095)
    assert forms[co.ConsentScope.RESEARCH] == (2, 1825)
    assert forms[co.ConsentScope.DATA_SHARING] == (2, 730)
    assert {forms[s] for s in co.CONTACT_SCOPES} == {(3, 730)}
    assert all(co.current_form(scope).renewal_window_days == 90 for scope in co.ConsentScope)


def test_grant_expiry_derives_from_form_validity() -> None:
    grant = co.make_grant("CG-1", "D-1", co.ConsentScope.DONATION,
                          granted_on=GRANTED, actor=" nurse-1 ")
    assert grant.form_version == 4 and grant.actor == "nurse-1"
    assert grant.expires_on == date(2029, 12, 25)  # 1095 days, leap 2028
    contact = co.make_grant("CG-2", "D-1", co.ConsentScope.CONTACT_EMAIL, granted_on=GRANTED,
                         actor="nurse-1", method=co.ConsentMethod.ONLINE)
    assert contact.expires_on == date(2028, 12, 25)  # 730 days


def test_grant_on_superseded_or_unpublished_form_refused() -> None:
    refused("superseded_form_version", lambda: co.make_grant(
        "CG-1", "D-1", co.ConsentScope.DONATION, granted_on=GRANTED, actor="n", form_version=3))
    refused("unknown_form_version", lambda: co.make_grant(
        "CG-1", "D-1", co.ConsentScope.DONATION, granted_on=GRANTED, actor="n", form_version=5))
    refused("form_not_yet_effective", lambda: co.make_grant(
        "CG-1", "D-1", co.ConsentScope.DONATION, granted_on=date(2025, 12, 31), actor="n"))


def test_grant_with_wrong_expiry_or_blank_actor_refused() -> None:
    wrong = co.ConsentGrant("CG-1", "D-1", co.ConsentScope.TESTING, 4, co.ConsentMethod.PAPER,
                         GRANTED, date(2027, 1, 1), "nurse-1")
    refused("consent_expiry_mismatch", lambda: co.validate_grant(wrong))
    refused("blank_actor", lambda: co.make_grant(
        "CG-1", "D-1", co.ConsentScope.TESTING, granted_on=GRANTED, actor="  "))
