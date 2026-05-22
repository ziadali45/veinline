"""Donor consent: scoped, versioned, withdrawable, expiring.

Consent is never one blanket yes. A donor grants each scope on the
current version of that scope's form, for a fixed validity window;
withdrawing a scope has named operational effects, and a scope whose
form has moved on, whose window has closed, or whose prerequisite is
missing needs re-consent before it counts again. Coverage is exact:
the required groups are donation, testing, and at least one contact
channel, so research or data-sharing silence is a choice, not a gap.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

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


class ConsentStatus(ParseableEnum):
    MISSING = "missing"
    ACTIVE = "active"
    EXPIRING_SOON = "expiring_soon"
    EXPIRED = "expired"
    WITHDRAWN = "withdrawn"
    SUPERSEDED_FORM = "superseded_form"
    SUSPENDED = "suspended"


# Why a scope needs (re-)consent, by status. Silence on an optional
# scope is a choice and raises no trigger; losing a required scope
# always does, as does any grant ageing out from under the donor.
_TRIGGERS = {
    ConsentStatus.EXPIRED: "renewal_after_expiry",
    ConsentStatus.SUPERSEDED_FORM: "form_version_superseded",
    ConsentStatus.EXPIRING_SOON: "renewal_window_open",
    ConsentStatus.SUSPENDED: "prerequisite_consent_missing",
}
_COVERED = frozenset({ConsentStatus.ACTIVE, ConsentStatus.EXPIRING_SOON})


@dataclass(frozen=True)
class ScopeConsent:
    """One scope's standing for one donor on one date."""

    scope: ConsentScope
    status: ConsentStatus
    grant: ConsentGrant | None
    withdrawal: ConsentWithdrawal | None
    days_to_expiry: int | None
    reconsent_trigger: str | None

    @property
    def covered(self) -> bool:
        return self.status in _COVERED


@dataclass(frozen=True)
class DonorConsent:
    """Every scope's standing, with exact required coverage."""

    donor_id: str
    as_of: date
    scopes: tuple[ScopeConsent, ...]

    def scope(self, scope: ConsentScope) -> ScopeConsent:
        return next(item for item in self.scopes if item.scope is scope)

    @property
    def covered_scopes(self) -> tuple[ConsentScope, ...]:
        return tuple(item.scope for item in self.scopes if item.covered)

    @property
    def contact_channels(self) -> tuple[ConsentScope, ...]:
        return tuple(scope for scope in self.covered_scopes if scope.is_contact)

    @property
    def scope_coverage(self) -> Fraction:
        return Fraction(len(self.covered_scopes), len(ConsentScope))

    @property
    def required_coverage(self) -> Fraction:
        met = sum(self.scope(scope).covered for scope in REQUIRED_SCOPES)
        return Fraction(met + bool(self.contact_channels), len(REQUIRED_SCOPES) + 1)

    @property
    def coverage_gaps(self) -> tuple[str, ...]:
        gaps = [f"{scope.value}_{self.scope(scope).status.value}"
                for scope in REQUIRED_SCOPES if not self.scope(scope).covered]
        if not self.contact_channels:
            gaps.append("contact_channel_missing")
        return tuple(gaps)

    @property
    def coverage_gap(self) -> bool:
        return bool(self.coverage_gaps)

    @property
    def can_donate(self) -> bool:
        return all(self.scope(scope).covered for scope in REQUIRED_SCOPES)

    @property
    def reconsent_triggers(self) -> tuple[str, ...]:
        triggers = [item.reconsent_trigger for item in self.scopes if item.reconsent_trigger]
        if not self.contact_channels:
            triggers.append("contact_channel_required")
        return tuple(dict.fromkeys(triggers))


def _trigger(scope: ConsentScope, status: ConsentStatus) -> str | None:
    if status in _TRIGGERS:
        return _TRIGGERS[status]
    if scope in REQUIRED_SCOPES and status is ConsentStatus.MISSING:
        return "initial_consent_required"
    if scope in REQUIRED_SCOPES and status is ConsentStatus.WITHDRAWN:
        return "reconsent_after_withdrawal"
    return None


def _base_status(grant: ConsentGrant | None, withdrawal: ConsentWithdrawal | None,
                 as_of: date) -> ConsentStatus:
    if grant is None:
        return ConsentStatus.MISSING
    if withdrawal is not None:
        return ConsentStatus.WITHDRAWN
    if as_of >= grant.expires_on:  # expires_on is the first uncovered day
        return ConsentStatus.EXPIRED
    if grant.form_version < current_form(grant.scope).version:
        return ConsentStatus.SUPERSEDED_FORM
    if (grant.expires_on - as_of).days <= current_form(grant.scope).renewal_window_days:
        return ConsentStatus.EXPIRING_SOON
    return ConsentStatus.ACTIVE


def assess_consent(donor_id: str, grants: Sequence[ConsentGrant],
                   withdrawals: Sequence[ConsentWithdrawal], *, as_of: date) -> DonorConsent:
    """Judge every scope from the latest grant on or before ``as_of``.

    A grant whose prerequisite scope is not covered is suspended, not
    deleted: restoring testing consent restores donation consent with
    it, while the withdrawal effects already applied stand.
    """
    withdrawn = {item.grant_id: item for item in withdrawals if item.withdrawn_on <= as_of}
    latest: dict[ConsentScope, ConsentGrant] = {}
    for grant in grants:
        if grant.granted_on <= as_of and (grant.scope not in latest or
                (grant.granted_on, grant.grant_id) >=
                (latest[grant.scope].granted_on, latest[grant.scope].grant_id)):
            latest[grant.scope] = grant
    base = {scope: _base_status(latest.get(scope),
                                withdrawn.get(latest[scope].grant_id) if scope in latest
                                else None, as_of)
            for scope in ConsentScope}
    judged = []
    for scope in ConsentScope:
        status = base[scope]
        prerequisite = PREREQUISITES.get(scope)
        if status in _COVERED and prerequisite is not None and base[prerequisite] not in _COVERED:
            status = ConsentStatus.SUSPENDED
        current = latest.get(scope)
        judged.append(ScopeConsent(
            scope, status, current,
            withdrawn.get(current.grant_id) if current else None,
            (current.expires_on - as_of).days if current else None, _trigger(scope, status)))
    return DonorConsent(donor_id, as_of, tuple(judged))


def grant_refusal(standing: ScopeConsent) -> str | None:
    """Why a fresh grant is refused, or None when (re-)granting is due.

    Renewal opens inside the renewal window and after expiry,
    withdrawal, or a form supersession; an active grant outside the
    window already covers the scope, so re-granting it is a duplicate.
    """
    if standing.status in (ConsentStatus.ACTIVE, ConsentStatus.SUSPENDED):
        return "duplicate_active_consent"
    return None
