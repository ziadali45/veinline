"""Donor assessments and deferrals: recorded eligibility outcomes.

An assessment is one evaluation of a donor on a date; a deferral is a
standing instruction that the donor must not donate, either until a
date (temporary) or indefinitely (permanent). Permanent deferrals
cannot be lifted through this area: reversing one is a medical
decision recorded elsewhere, never a routine operator action.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum

from veinline.donations import DonationKind, require_plausible_haemoglobin
from veinline.failures import reject
from veinline.validation import parse_enum, require_identifier, require_text


@dataclass(frozen=True)
class DonorAssessment:
    assessment_id: str
    donor_id: str
    assessed_on: date
    donation_kind: DonationKind
    haemoglobin_g_l: int | None
    eligible: bool
    reason_codes: tuple[str, ...]
    reassess_on: date | None
    actor: str


def validate_assessment_inputs(
    assessment_id: str, donor_id: str, haemoglobin_g_l: int | None
) -> None:
    require_identifier(assessment_id, "assessment_id")
    require_identifier(donor_id, "donor_id")
    if haemoglobin_g_l is not None:
        require_plausible_haemoglobin(haemoglobin_g_l)


class DeferralKind(Enum):
    TEMPORARY = "temporary"
    PERMANENT = "permanent"

    @classmethod
    def parse(cls, text: str) -> DeferralKind:
        return parse_enum(cls, text, field="deferral_kind")


@dataclass(frozen=True)
class DonorDeferral:
    deferral_id: str
    donor_id: str
    kind: DeferralKind
    reason: str
    recorded_on: date
    actor: str
    deferred_until: date | None = None
    lifted_on: date | None = None
    lifted_by: str = ""

    def is_active_on(self, day: date) -> bool:
        """True when this deferral bars donation on ``day``.

        A temporary deferral bars dates before ``deferred_until``;
        the donor may be reassessed on that date itself, matching the
        eligibility policy's reading of the same field.
        """
        if self.lifted_on is not None or day < self.recorded_on:
            return False
        if self.kind is DeferralKind.PERMANENT:
            return True
        return self.deferred_until is not None and day < self.deferred_until


def validate_deferral(deferral: DonorDeferral) -> DonorDeferral:
    """Return a normalised deferral, refusing incomplete instructions."""
    require_identifier(deferral.deferral_id, "deferral_id")
    require_identifier(deferral.donor_id, "donor_id")
    reason = require_text(deferral.reason, "deferral_reason")
    require_text(deferral.actor, "actor")
    if deferral.kind is DeferralKind.TEMPORARY:
        if deferral.deferred_until is None:
            reject("temporary deferral needs a date", "temporary_deferral_without_date")
        if deferral.deferred_until <= deferral.recorded_on:
            reject("deferred_until must be after recorded date", "deferred_until_not_future")
    elif deferral.deferred_until is not None:
        reject("permanent deferral has no date", "permanent_deferral_with_date")
    return DonorDeferral(
        deferral_id=deferral.deferral_id.strip(),
        donor_id=deferral.donor_id.strip(),
        kind=deferral.kind,
        reason=reason,
        recorded_on=deferral.recorded_on,
        actor=deferral.actor.strip(),
        deferred_until=deferral.deferred_until,
        lifted_on=deferral.lifted_on,
        lifted_by=deferral.lifted_by.strip(),
    )
