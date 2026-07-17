"""Derived donor consent standing.

Scope, form, grant, and withdrawal records live in
veinline.consent_records and are re-exported here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.consent_records import (
    CONTACT_SCOPES,
    CURRENT_FORMS,
    PREREQUISITES,
    REQUIRED_SCOPES,
    WITHDRAWAL_EFFECTS,
    ConsentForm,
    ConsentGrant,
    ConsentMethod,
    ConsentScope,
    ConsentWithdrawal,
    current_form,
    make_grant,
    validate_grant,
    validate_withdrawal,
    withdrawal_effects,
)
from veinline.validation import ParseableEnum

__all__ = [
    "CONTACT_SCOPES",
    "CURRENT_FORMS",
    "PREREQUISITES",
    "REQUIRED_SCOPES",
    "WITHDRAWAL_EFFECTS",
    "ConsentForm",
    "ConsentGrant",
    "ConsentMethod",
    "ConsentScope",
    "ConsentStatus",
    "ConsentWithdrawal",
    "DonorConsent",
    "ScopeConsent",
    "assess_consent",
    "current_form",
    "grant_refusal",
    "make_grant",
    "validate_grant",
    "validate_withdrawal",
    "withdrawal_effects",
]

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
