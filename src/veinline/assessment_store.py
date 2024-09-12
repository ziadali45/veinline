"""Persistence for donor assessments and deferrals.

Recording an assessment evaluates eligibility against the donor's
real donation history. When the donor is ineligible and time alone
can change the answer, a temporary deferral is recorded in the same
transaction so the donor record and the deferral ledger cannot drift
apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline.deferrals import (
    DeferralKind,
    DonorAssessment,
    DonorDeferral,
    validate_assessment_inputs,
    validate_deferral,
)
from veinline.donation_store import DonationStore
from veinline.donations import DonationKind
from veinline.donors import Eligibility
from veinline.failures import block
from veinline.repository import Repository
from veinline.store import Store


@dataclass(frozen=True)
class AssessmentOutcome:
    assessment_id: str
    eligibility: Eligibility
    deferral_id: str | None


class AssessmentStore(Repository):
    """Assessments and deferrals, composing donations for history."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._donations = DonationStore(store)

    def _apply_deferral(
        self, donor_id: str, until: date | None, reason: str, permanent: bool, *, actor: str
    ) -> None:
        self._store.update_donor_deferral(
            donor_id,
            deferred_until=until,
            reason=reason,
            permanently_deferred=permanent,
            actor=actor,
        )

    def record_assessment(
        self,
        assessment_id: str,
        donor_id: str,
        on: date,
        kind: DonationKind,
        *,
        haemoglobin_g_l: int | None,
        actor: str,
    ) -> AssessmentOutcome:
        """Assess, persist, and defer temporarily when a reassess date exists.

        The derived deferral id is ``<assessment_id>-deferral``. No second
        deferral is created when the donor is already deferred at least
        as long, so reassessing a deferred donor does not stack rows.
        """
        with self._write(actor) as assessor:
            validate_assessment_inputs(assessment_id, donor_id, haemoglobin_g_l)
            donor = self._store.get_donor(donor_id)
            self._require_new("donor_assessments", assessment_id, "duplicate_assessment")
            eligibility = self._donations.assess_from_history(
                donor_id,
                on=on,
                haemoglobin_g_l=haemoglobin_g_l,
                for_platelets=kind is DonationKind.PLATELETS,
            )
            record = DonorAssessment(
                assessment_id,
                donor_id,
                on,
                kind,
                haemoglobin_g_l,
                eligibility.eligible,
                eligibility.reason_codes,
                eligibility.reassess_on,
                assessor,
            )
            self._insert("donor_assessments", record)
            verdict = "eligible" if eligibility.eligible else ",".join(eligibility.reason_codes)
            self._audit(assessor, "assessment.record", "assessment", assessment_id, verdict)
            deferral_id: str | None = None
            already_covered = (
                donor.deferred_until is not None
                and eligibility.reassess_on is not None
                and donor.deferred_until >= eligibility.reassess_on
            )
            if not eligibility.eligible and eligibility.reassess_on and not already_covered:
                deferral = validate_deferral(
                    DonorDeferral(
                        f"{assessment_id}-deferral",
                        donor_id,
                        DeferralKind.TEMPORARY,
                        f"assessment {assessment_id}: {verdict}",
                        on,
                        assessor,
                        deferred_until=eligibility.reassess_on,
                    )
                )
                self._insert("donor_deferrals", deferral)
                self._apply_deferral(
                    donor_id, deferral.deferred_until, deferral.reason, False, actor=assessor
                )
                self._audit(
                    assessor, "deferral.record", "deferral", deferral.deferral_id, deferral.reason
                )
                deferral_id = deferral.deferral_id
            return AssessmentOutcome(assessment_id, eligibility, deferral_id)

    def list_assessments(
        self, donor_id: str, limit: int = 100, offset: int = 0
    ) -> tuple[DonorAssessment, ...]:
        self._store.get_donor(donor_id)
        return self._page(
            "donor_assessments",
            {"donor_id": donor_id},
            "assessed_on, assessment_id",
            DonorAssessment,
            limit=limit,
            offset=offset,
        )

    def get_deferral(self, deferral_id: str) -> DonorDeferral:
        return self._get("donor_deferrals", deferral_id, "deferral_not_found", DonorDeferral)

    def record_deferral(self, deferral: DonorDeferral, *, actor: str) -> DonorDeferral:
        """Record a deferral and update the donor state atomically.

        A temporary deferral cannot replace a permanent one; recording a
        permanent deferral over a temporary one is allowed and wins.
        """
        with self._write(actor) as recorder:
            cleaned = validate_deferral(deferral)
            donor = self._store.get_donor(cleaned.donor_id)
            if donor.permanently_deferred and cleaned.kind is DeferralKind.TEMPORARY:
                block(
                    f"donor {cleaned.donor_id} is permanently deferred",
                    "donor_permanently_deferred",
                )
            self._require_new("donor_deferrals", cleaned.deferral_id, "duplicate_deferral")
            self._insert("donor_deferrals", cleaned)
            self._apply_deferral(
                cleaned.donor_id,
                cleaned.deferred_until,
                cleaned.reason,
                cleaned.kind is DeferralKind.PERMANENT,
                actor=recorder,
            )
            detail = f"{cleaned.kind.value}: {cleaned.reason}"
            self._audit(recorder, "deferral.record", "deferral", cleaned.deferral_id, detail)
            return self.get_deferral(cleaned.deferral_id)

    def lift_deferral(self, deferral_id: str, *, on: date, actor: str) -> DonorDeferral:
        """Lift an active temporary deferral, clearing matching donor state.

        Permanent deferrals cannot be lifted here, an already-lifted or
        expired deferral has nothing to lift, and donor state is cleared
        only when it still matches this deferral's date, so lifting an
        older deferral never erases a newer one.
        """
        with self._write(actor) as lifter:
            deferral = self.get_deferral(deferral_id)
            if deferral.kind is DeferralKind.PERMANENT:
                block("a permanent deferral cannot be lifted", "permanent_deferral_cannot_lift")
            if deferral.lifted_on is not None:
                block(
                    f"deferral {deferral_id} was lifted on {deferral.lifted_on}",
                    "deferral_already_lifted",
                )
            if not deferral.is_active_on(on):
                block(f"deferral {deferral_id} is not active on {on}", "deferral_not_active")
            self._update(
                "donor_deferrals", deferral_id, {"lifted_on": on.isoformat(), "lifted_by": lifter}
            )
            donor = self._store.get_donor(deferral.donor_id)
            if donor.deferred_until == deferral.deferred_until and not donor.permanently_deferred:
                self._apply_deferral(
                    deferral.donor_id, None, donor.deferral_reason, False, actor=lifter
                )
            self._audit(lifter, "deferral.lift", "deferral", deferral_id, on.isoformat())
            return self.get_deferral(deferral_id)

    def list_deferrals(
        self, donor_id: str, limit: int = 100, offset: int = 0
    ) -> tuple[DonorDeferral, ...]:
        self._store.get_donor(donor_id)
        return self._page(
            "donor_deferrals",
            {"donor_id": donor_id},
            "recorded_on, deferral_id",
            DonorDeferral,
            limit=limit,
            offset=offset,
        )
