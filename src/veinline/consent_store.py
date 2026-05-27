"""Persistence for donor consent grants and withdrawals.

Rows freeze what was granted or withdrawn, on which form version, by
whom; standing, coverage, suspension, and re-consent triggers are
derived live by ``veinline.consent.assess_consent``, so a form
supersession or an expiry changes the answer without rewriting
history. Renewal is a new grant row, never an edit. Every write
carries actor and audit in one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from fractions import Fraction

from veinline import consent as co
from veinline.failures import block
from veinline.repository import Repository
from veinline.validation import exact_rate, validate_page

_WITHDRAWABLE = frozenset({co.ConsentStatus.ACTIVE, co.ConsentStatus.EXPIRING_SOON,
                           co.ConsentStatus.SUSPENDED})


class ConsentStore(Repository):
    """Consent grants and withdrawals over a shared store."""

    def grant(self, grant: co.ConsentGrant, *, at: datetime, actor: str) -> co.DonorConsent:
        """Record one grant, audited; duplicates and gaps refused.

        A live grant for the scope refuses a second one until its
        renewal window opens, and a scope whose prerequisite is not
        covered (donation without testing) cannot be granted into a
        suspension the donor never agreed to.
        """
        with self._write(actor, at) as recorder:
            checked = co.validate_grant(replace(grant, actor=recorder))
            self._store.get_donor(checked.donor_id)
            self._require_new("consent_grants", checked.grant_id, "duplicate_consent_grant")
            standing = self.standing(checked.donor_id, as_of=checked.granted_on)
            refusal = co.grant_refusal(standing.scope(checked.scope))
            if refusal is not None:
                block(f"{checked.donor_id} already holds live {checked.scope.value} consent",
                      refusal)
            prerequisite = co.PREREQUISITES.get(checked.scope)
            if prerequisite is not None and not standing.scope(prerequisite).covered:
                block(f"{checked.scope.value} consent needs covered {prerequisite.value} "
                      "consent first", "prerequisite_consent_missing")
            self._insert("consent_grants", checked)
            judged = self.standing(checked.donor_id, as_of=checked.granted_on)
            self._audit_event(recorder, "consent.grant", checked.grant_id,
                              f"{checked.donor_id} {checked.scope.value} "
                              f"form v{checked.form_version} {checked.method.value} "
                              f"expires {checked.expires_on.isoformat()} "
                              f"required coverage {judged.required_coverage} "
                              f"gaps {','.join(judged.coverage_gaps) or '-'}")
        return judged

    def withdraw(self, withdrawal_id: str, donor_id: str, scope: co.ConsentScope, *,
                 reason: str, at: datetime, actor: str,
                 notes: str = "") -> tuple[co.ConsentWithdrawal, co.DonorConsent]:
        """Withdraw the live grant for one scope, audited with effects."""
        with self._write(actor, at) as recorder:
            self._store.get_donor(donor_id.strip())
            standing = self.standing(donor_id.strip(), as_of=at.date())
            current = standing.scope(scope)
            if current.grant is None or current.status not in _WITHDRAWABLE:
                block(f"{donor_id.strip()} holds no live {scope.value} consent to withdraw "
                      f"({current.status.value})", "consent_not_active")
            checked = co.validate_withdrawal(co.ConsentWithdrawal(
                withdrawal_id, current.grant.grant_id, donor_id.strip(), scope, at.date(),
                reason, recorder, notes=notes), current.grant)
            self._require_new("consent_withdrawals", checked.withdrawal_id,
                              "duplicate_consent_withdrawal")
            self._insert("consent_withdrawals", checked)
            judged = self.standing(checked.donor_id, as_of=at.date())
            self._audit_event(recorder, "consent.withdraw", checked.withdrawal_id,
                              f"{checked.donor_id} {scope.value} grant {checked.grant_id} "
                              f"reason {checked.reason} "
                              f"effects {','.join(checked.effects)} "
                              f"required coverage {judged.required_coverage} "
                              f"gaps {','.join(judged.coverage_gaps) or '-'}")
        return checked, judged

    def standing(self, donor_id: str, *, as_of: date) -> co.DonorConsent:
        """One registered donor's consent standing on a date."""
        self._store.get_donor(donor_id.strip())
        grants = self._query_records(
            co.ConsentGrant,
            "SELECT * FROM consent_grants WHERE donor_id = ?"
            " ORDER BY granted_on, grant_id", (donor_id.strip(),))
        withdrawals = self._query_records(
            co.ConsentWithdrawal,
            "SELECT * FROM consent_withdrawals WHERE donor_id = ?"
            " ORDER BY withdrawn_on, withdrawal_id", (donor_id.strip(),))
        return co.assess_consent(donor_id.strip(), grants, withdrawals, as_of=as_of)

    def summary(self, *, as_of: date, limit: int = 100, offset: int = 0) -> ConsentSummary:
        """Coverage across the paged registered donors, exact."""
        validate_page(limit, offset)
        donor_ids = [str(row["donor_id"]) for row in self._query(
            "SELECT donor_id FROM donors ORDER BY donor_id LIMIT ? OFFSET ?",
            (limit, offset))]
        return ConsentSummary(as_of, tuple(self.standing(d, as_of=as_of) for d in donor_ids))


@dataclass(frozen=True)
class ConsentSummary:
    """Aggregate consent coverage over a page of donors."""

    as_of: date
    standings: tuple[co.DonorConsent, ...]

    @property
    def donors(self) -> int:
        return len(self.standings)

    @property
    def fully_covered_donors(self) -> int:
        return sum(not item.coverage_gap for item in self.standings)

    @property
    def gap_donors(self) -> tuple[str, ...]:
        return tuple(item.donor_id for item in self.standings if item.coverage_gap)

    @property
    def coverage_gap(self) -> bool:
        return bool(self.gap_donors)

    @property
    def required_coverage(self) -> Fraction | None:
        """Covered required groups over all required groups, exact."""
        if not self.standings:
            return None
        covered = sum((item.required_coverage for item in self.standings), Fraction(0))
        return covered / self.donors

    def scope_coverage(self, scope: co.ConsentScope) -> Fraction | None:
        """Share of the page's donors covered for one scope, exact."""
        covered = sum(item.scope(scope).covered for item in self.standings)
        return exact_rate(covered, self.donors)

    @property
    def expiring_soon(self) -> tuple[str, ...]:
        return tuple(f"{item.donor_id}:{scope.scope.value}" for item in self.standings
                     for scope in item.scopes
                     if scope.status is co.ConsentStatus.EXPIRING_SOON)

    @property
    def reconsent_triggers(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(trigger for item in self.standings
                                   for trigger in item.reconsent_triggers))
