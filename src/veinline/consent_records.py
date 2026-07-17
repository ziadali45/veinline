"""Donor consent scope, form, grant, and withdrawal records.

Split from veinline.consent, which keeps derived consent standing
and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import ParseableEnum, cleaned_record, require_identifier, require_text


class ConsentScope(ParseableEnum):
    DONATION = "donation"
    TESTING = "testing"
    RESEARCH = "research"
    CONTACT_EMAIL = "contact_email"
    CONTACT_SMS = "contact_sms"
    CONTACT_PHONE = "contact_phone"
    CONTACT_POST = "contact_post"
    DATA_SHARING = "data_sharing"

    @property
    def is_contact(self) -> bool:
        return self in CONTACT_SCOPES


CONTACT_SCOPES = frozenset({ConsentScope.CONTACT_EMAIL, ConsentScope.CONTACT_SMS,
                            ConsentScope.CONTACT_PHONE, ConsentScope.CONTACT_POST})
# Scopes a donation cannot proceed without, contact counted as a group.
REQUIRED_SCOPES = (ConsentScope.DONATION, ConsentScope.TESTING)
# Granting the key scope is meaningless while its prerequisite stands
# ungranted: donated blood is always safety-tested, and research or
# shared extracts are drawn from tested donations.
PREREQUISITES: dict[ConsentScope, ConsentScope] = {
    ConsentScope.DONATION: ConsentScope.TESTING,
    ConsentScope.RESEARCH: ConsentScope.TESTING,
    ConsentScope.DATA_SHARING: ConsentScope.TESTING,
}


class ConsentMethod(ParseableEnum):
    IN_PERSON = "in_person"
    PAPER = "paper"
    ONLINE = "online"
    PHONE = "phone"


@dataclass(frozen=True)
class ConsentForm:
    """The current published form for one scope."""

    scope: ConsentScope
    version: int
    effective_on: date
    validity_days: int
    renewal_window_days: int = 90


_FORMS = (
    ConsentForm(ConsentScope.DONATION, 4, date(2026, 1, 1), 1095),
    ConsentForm(ConsentScope.TESTING, 4, date(2026, 1, 1), 1095),
    ConsentForm(ConsentScope.RESEARCH, 2, date(2025, 7, 1), 1825),
    ConsentForm(ConsentScope.CONTACT_EMAIL, 3, date(2026, 1, 1), 730),
    ConsentForm(ConsentScope.CONTACT_SMS, 3, date(2026, 1, 1), 730),
    ConsentForm(ConsentScope.CONTACT_PHONE, 3, date(2026, 1, 1), 730),
    ConsentForm(ConsentScope.CONTACT_POST, 3, date(2026, 1, 1), 730),
    ConsentForm(ConsentScope.DATA_SHARING, 2, date(2025, 7, 1), 730),
)
CURRENT_FORMS: dict[ConsentScope, ConsentForm] = {form.scope: form for form in _FORMS}


def current_form(scope: ConsentScope) -> ConsentForm:
    return CURRENT_FORMS[scope]


# What withdrawing each scope does, exactly. Already-issued components
# and anonymised aggregates cannot be un-happened, so the effects stop
# future use and quarantine what is still in hand for review; safety
# notification about a past donation is a duty, not marketing, and
# survives contact withdrawal by letter.
WITHDRAWAL_EFFECTS: dict[ConsentScope, tuple[str, ...]] = {
    ConsentScope.DONATION: ("stop_future_donations", "cancel_pending_appointments",
                            "quarantine_unissued_components_for_review"),
    ConsentScope.TESTING: ("stop_non_mandatory_testing", "suspend_donation_consent",
                           "block_component_release_pending_review",
                           "retain_mandatory_safety_results"),
    ConsentScope.RESEARCH: ("stop_new_research_use", "exclude_from_future_extracts",
                            "anonymised_aggregates_retained"),
    ConsentScope.CONTACT_EMAIL: ("stop_email_recruitment", "safety_notice_by_letter_retained"),
    ConsentScope.CONTACT_SMS: ("stop_sms_recruitment", "safety_notice_by_letter_retained"),
    ConsentScope.CONTACT_PHONE: ("stop_phone_recruitment", "safety_notice_by_letter_retained"),
    ConsentScope.CONTACT_POST: ("stop_post_recruitment", "safety_notice_by_letter_retained"),
    ConsentScope.DATA_SHARING: ("stop_external_sharing", "revoke_pending_extracts",
                                "shared_anonymised_data_retained"),
}


def withdrawal_effects(scope: ConsentScope) -> tuple[str, ...]:
    return WITHDRAWAL_EFFECTS[scope]


@dataclass(frozen=True)
class ConsentGrant(Noted):
    """One grant of one scope on one form version, mirroring its table."""

    grant_id: str
    donor_id: str
    scope: ConsentScope
    form_version: int
    method: ConsentMethod
    granted_on: date
    expires_on: date
    actor: str


def make_grant(grant_id: str, donor_id: str, scope: ConsentScope, *, granted_on: date,
               actor: str, method: ConsentMethod = ConsentMethod.IN_PERSON,
               form_version: int | None = None, notes: str = "") -> ConsentGrant:
    """Grant on the current form; expiry derives from its validity."""
    form = current_form(scope)
    version = form.version if form_version is None else form_version
    expires = granted_on + timedelta(days=form.validity_days)
    return validate_grant(ConsentGrant(grant_id, donor_id, scope, version, method,
                                       granted_on, expires, actor, notes=notes))


def validate_grant(grant: ConsentGrant) -> ConsentGrant:
    form = current_form(grant.scope)
    if grant.form_version < form.version:
        reject(f"form v{grant.form_version} for {grant.scope.value} is superseded by "
               f"v{form.version}; re-consent on the current form", "superseded_form_version")
    if grant.form_version > form.version:
        reject(f"form v{grant.form_version} for {grant.scope.value} is not published; "
               f"current is v{form.version}", "unknown_form_version")
    if grant.granted_on < form.effective_on:
        reject(f"form v{form.version} for {grant.scope.value} takes effect "
               f"{form.effective_on.isoformat()}", "form_not_yet_effective")
    expected = grant.granted_on + timedelta(days=form.validity_days)
    if grant.expires_on != expected:
        reject(f"expires_on must be {expected.isoformat()} "
               f"({form.validity_days} days for {grant.scope.value})", "consent_expiry_mismatch")
    return cleaned_record(grant, grant_id=require_identifier, donor_id=require_identifier,
                          actor=(require_text, "actor"))

@dataclass(frozen=True)
class ConsentWithdrawal(Noted):
    """One withdrawal of one grant, mirroring its table."""

    withdrawal_id: str
    grant_id: str
    donor_id: str
    scope: ConsentScope
    withdrawn_on: date
    reason: str
    actor: str

    @property
    def effects(self) -> tuple[str, ...]:
        return withdrawal_effects(self.scope)


def validate_withdrawal(withdrawal: ConsentWithdrawal, grant: ConsentGrant) -> ConsentWithdrawal:
    if withdrawal.grant_id != grant.grant_id or withdrawal.donor_id != grant.donor_id:
        reject("withdrawal does not name the grant it withdraws", "withdrawal_grant_mismatch")
    if withdrawal.scope is not grant.scope:
        reject(f"withdrawal scope {withdrawal.scope.value} is not the grant's "
               f"{grant.scope.value}", "withdrawal_scope_mismatch")
    if withdrawal.withdrawn_on < grant.granted_on:
        reject("withdrawn_on precedes the grant it withdraws", "withdrawal_before_grant")
    return cleaned_record(withdrawal, withdrawal_id=require_identifier,
                          grant_id=require_identifier, donor_id=require_identifier,
                          reason=require_text, actor=(require_text, "actor"))


