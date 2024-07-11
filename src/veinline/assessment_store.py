"""Persistence for donor assessments and deferrals.

Recording an assessment evaluates eligibility against the donor's
real donation history. When the donor is ineligible and time alone
can change the answer, a temporary deferral is recorded in the same
transaction so the donor record and the deferral ledger cannot drift
apart.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date

from veinline.deferrals import (
    DeferralKind,
    DonorAssessment,
    DonorDeferral,
    validate_assessment_inputs,
    validate_deferral,
)
from veinline.donation_store import assess_from_history
from veinline.donations import DonationKind
from veinline.donors import Eligibility
from veinline.failures import block
from veinline.repository import (
    audit,
    fetch,
    insert,
    mutation,
    page,
    render_values,
    require_new,
    update,
)
from veinline.store import Store


@dataclass(frozen=True)
class AssessmentOutcome:
    assessment_id: str
    eligibility: Eligibility
    deferral_id: str | None


def _assessment_from_row(row: sqlite3.Row) -> DonorAssessment:
    return DonorAssessment(
        str(row["assessment_id"]),
        str(row["donor_id"]),
        date.fromisoformat(str(row["assessed_on"])),
        DonationKind.parse(str(row["donation_kind"])),
        int(row["haemoglobin_g_l"]) if row["haemoglobin_g_l"] is not None else None,
        bool(row["eligible"]),
        tuple(json.loads(str(row["reason_codes"]))),
        date.fromisoformat(str(row["reassess_on"])) if row["reassess_on"] else None,
        str(row["actor"]),
    )


def _insert_deferral_row(store: Store, deferral: DonorDeferral) -> None:
    insert(
        store,
        "donor_deferrals",
        render_values(deferral, storage=True),
    )


def _apply_deferral(
    store: Store, donor_id: str, until: date | None, reason: str, permanent: bool, *, actor: str
) -> None:
    store.update_donor_deferral(
        donor_id,
        deferred_until=until,
        reason=reason,
        permanently_deferred=permanent,
        actor=actor,
    )


@mutation
def record_assessment(
    store: Store,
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
    validate_assessment_inputs(assessment_id, donor_id, haemoglobin_g_l)
    donor = store.get_donor(donor_id)
    require_new(store, "donor_assessments", assessment_id, "duplicate_assessment")
    eligibility = assess_from_history(
        store,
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
        actor,
    )
    insert(
        store,
        "donor_assessments",
        render_values(record, storage=True),
    )
    verdict = "eligible" if eligibility.eligible else ",".join(eligibility.reason_codes)
    audit(store, actor, "assessment.record", assessment_id, verdict)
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
                actor,
                deferred_until=eligibility.reassess_on,
            )
        )
        _insert_deferral_row(store, deferral)
        _apply_deferral(
            store, donor_id, deferral.deferred_until, deferral.reason, False, actor=actor
        )
        audit(store, actor, "deferral.record", deferral.deferral_id, deferral.reason)
        deferral_id = deferral.deferral_id
    return AssessmentOutcome(assessment_id, eligibility, deferral_id)


def list_assessments(
    store: Store, donor_id: str, limit: int = 100, offset: int = 0
) -> tuple[DonorAssessment, ...]:
    store.get_donor(donor_id)
    donor_filter = [("donor_id = ?", donor_id)]
    assessment_rows = page(
        store, "donor_assessments", donor_filter, "assessed_on, assessment_id", (limit, offset)
    )
    return tuple(map(_assessment_from_row, assessment_rows))


def _deferral_from_row(row: sqlite3.Row) -> DonorDeferral:
    return DonorDeferral(
        str(row["deferral_id"]),
        str(row["donor_id"]),
        DeferralKind.parse(str(row["kind"])),
        str(row["reason"]),
        date.fromisoformat(str(row["recorded_on"])),
        str(row["actor"]),
        date.fromisoformat(str(row["deferred_until"])) if row["deferred_until"] else None,
        date.fromisoformat(str(row["lifted_on"])) if row["lifted_on"] else None,
        str(row["lifted_by"]),
    )


def get_deferral(store: Store, deferral_id: str) -> DonorDeferral:
    row = fetch(store, "donor_deferrals", deferral_id, "deferral_not_found")
    return _deferral_from_row(row)


@mutation
def record_deferral(store: Store, deferral: DonorDeferral, *, actor: str) -> DonorDeferral:
    """Record a deferral and update the donor state atomically.

    A temporary deferral cannot replace a permanent one; recording a
    permanent deferral over a temporary one is allowed and wins.
    """
    cleaned = validate_deferral(deferral)
    donor = store.get_donor(cleaned.donor_id)
    if donor.permanently_deferred and cleaned.kind is DeferralKind.TEMPORARY:
        block(f"donor {cleaned.donor_id} is permanently deferred", "donor_permanently_deferred")
    require_new(store, "donor_deferrals", cleaned.deferral_id, "duplicate_deferral")
    _insert_deferral_row(store, cleaned)
    _apply_deferral(
        store,
        cleaned.donor_id,
        cleaned.deferred_until,
        cleaned.reason,
        cleaned.kind is DeferralKind.PERMANENT,
        actor=actor,
    )
    detail = f"{cleaned.kind.value}: {cleaned.reason}"
    audit(store, actor, "deferral.record", cleaned.deferral_id, detail)
    return get_deferral(store, cleaned.deferral_id)


@mutation
def lift_deferral(store: Store, deferral_id: str, *, on: date, actor: str) -> DonorDeferral:
    """Lift an active temporary deferral, clearing matching donor state.

    Permanent deferrals cannot be lifted here, an already-lifted or
    expired deferral has nothing to lift, and donor state is cleared
    only when it still matches this deferral's date, so lifting an
    older deferral never erases a newer one.
    """
    deferral = get_deferral(store, deferral_id)
    if deferral.kind is DeferralKind.PERMANENT:
        block("a permanent deferral cannot be lifted", "permanent_deferral_cannot_lift")
    if deferral.lifted_on is not None:
        block(
            f"deferral {deferral_id} was lifted on {deferral.lifted_on}",
            "deferral_already_lifted",
        )
    if not deferral.is_active_on(on):
        block(f"deferral {deferral_id} is not active on {on}", "deferral_not_active")
    update(
        store,
        "donor_deferrals",
        deferral_id,
        {"lifted_on": on.isoformat(), "lifted_by": actor},
    )
    donor = store.get_donor(deferral.donor_id)
    if donor.deferred_until == deferral.deferred_until and not donor.permanently_deferred:
        _apply_deferral(store, deferral.donor_id, None, donor.deferral_reason, False, actor=actor)
    audit(store, actor, "deferral.lift", deferral_id, on.isoformat())
    return get_deferral(store, deferral_id)


def list_deferrals(
    store: Store, donor_id: str, limit: int = 100, offset: int = 0
) -> tuple[DonorDeferral, ...]:
    store.get_donor(donor_id)
    donor_filter = [("donor_id = ?", donor_id)]
    deferral_rows = page(
        store, "donor_deferrals", donor_filter, "recorded_on, deferral_id", (limit, offset)
    )
    return tuple(map(_deferral_from_row, deferral_rows))
