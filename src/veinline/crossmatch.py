"""Crossmatching: serological tests, electronic issue, and sample validity.

Only red-cell-bearing components are crossmatched. Plasma, platelets,
and cryoprecipitate are issued on group compatibility alone, because
the hazard a crossmatch detects -- recipient antibody against donor
red-cell antigen -- is not present in those components in the same way.

A crossmatch ages with the patient sample it was performed on, not
with the unit: a patient can form new antibodies after sampling, so
both methods share one 72-hour validity window and the expiry instant
itself is already too late. Electronic issue is a rule check over
recorded facts rather than a bench test, so it can pass or fail but
never come back inconclusive; an inconclusive serological result, by
contrast, is a real outcome that blocks issue until resolved.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum

from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import parse_enum, require_identifier, require_text

# Sample validity window shared by serological and electronic issue.
CROSSMATCH_VALIDITY_HOURS = 72

# Components carrying enough donor red cells to need a crossmatch.
_CROSSMATCHED_COMPONENTS = frozenset({ComponentType.RED_CELLS, ComponentType.WHOLE_BLOOD})


class CrossmatchMethod(Enum):
    SEROLOGICAL = "serological"
    ELECTRONIC = "electronic"

    @classmethod
    def parse(cls, text: str) -> CrossmatchMethod:
        return parse_enum(cls, text, field="crossmatch_method")


class CrossmatchResult(Enum):
    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    INCONCLUSIVE = "inconclusive"

    @classmethod
    def parse(cls, text: str) -> CrossmatchResult:
        return parse_enum(cls, text, field="crossmatch_result")


@dataclass(frozen=True)
class CrossmatchRecord:
    """One crossmatch of one unit against one patient sample.

    Field order mirrors the future table columns. The record is a
    plain value here; ``validate_crossmatch`` is the gate that
    normalises and checks it before anything is stored.
    """

    crossmatch_id: str
    allocation_id: str
    unit_id: str
    patient_ref: str
    method: CrossmatchMethod
    result: CrossmatchResult
    performed_at: datetime
    expires_at: datetime
    performed_by: str
    notes: str = ""


def crossmatch_expiry(performed_at: datetime) -> datetime:
    """End of the sample validity window that starts at performance."""
    require_aware(performed_at)
    return performed_at + timedelta(hours=CROSSMATCH_VALIDITY_HOURS)


def validate_crossmatch(record: CrossmatchRecord, *, now: datetime) -> CrossmatchRecord:
    """Return the normalised record, refusing anything unstoreable.

    The expiry is derived, never trusted: a stored expiry that differs
    from ``crossmatch_expiry(performed_at)`` means the row was written
    by something that did not know the validity rule, so it is refused
    rather than quietly recomputed over.
    """
    require_aware(now)
    require_aware(record.performed_at)
    require_aware(record.expires_at)
    cleaned = replace(
        record,
        crossmatch_id=require_identifier(record.crossmatch_id, "crossmatch_id"),
        allocation_id=require_identifier(record.allocation_id, "allocation_id"),
        unit_id=require_identifier(record.unit_id, "unit_id"),
        patient_ref=require_text(record.patient_ref, "patient_ref"),
        performed_by=require_text(record.performed_by, "performed_by"),
        notes=record.notes.strip(),
    )
    if cleaned.performed_at > now:
        reject(
            f"crossmatch {cleaned.crossmatch_id} performed in the future",
            "crossmatch_in_future",
        )
    if cleaned.expires_at != crossmatch_expiry(cleaned.performed_at):
        reject(
            f"crossmatch {cleaned.crossmatch_id} expiry does not match"
            f" the {CROSSMATCH_VALIDITY_HOURS}-hour sample window",
            "crossmatch_expiry_mismatch",
        )
    if (
        cleaned.method is CrossmatchMethod.ELECTRONIC
        and cleaned.result is CrossmatchResult.INCONCLUSIVE
    ):
        reject(
            "electronic issue is a rule check and cannot be inconclusive",
            "electronic_crossmatch_inconclusive",
        )
    return cleaned


def crossmatch_valid_at(record: CrossmatchRecord, at: datetime) -> bool:
    """True while a compatible result is inside its sample window.

    The window is half-open: the performance instant counts, the
    expiry instant does not.
    """
    require_aware(at)
    if record.result is not CrossmatchResult.COMPATIBLE:
        return False
    return record.performed_at <= at < record.expires_at


def crossmatch_refusal(
    record: CrossmatchRecord, *, patient_ref: str, unit_id: str, at: datetime
) -> str | None:
    """Why this record cannot support issuing ``unit_id`` to a patient.

    Identity mismatches are reported before result or timing problems:
    a record for a different unit or patient says nothing about this
    issue, however compatible or fresh it may be.
    """
    require_aware(at)
    if record.unit_id != unit_id:
        return "crossmatch_unit_mismatch"
    if record.patient_ref != patient_ref:
        return "crossmatch_patient_mismatch"
    if record.result is CrossmatchResult.INCOMPATIBLE:
        return "crossmatch_incompatible"
    if record.result is CrossmatchResult.INCONCLUSIVE:
        return "crossmatch_inconclusive"
    if at < record.performed_at:
        return "crossmatch_not_yet_performed"
    return "crossmatch_expired" if at >= record.expires_at else None


@dataclass(frozen=True)
class ElectronicIssueFacts:
    """Recorded facts an electronic issue decision is allowed to use.

    ``patient_group_confirmed`` means two concordant group
    determinations are on record; a single grouping, however recent,
    is not enough to issue without a serological crossmatch.
    """

    component_type: ComponentType
    unit_group: BloodGroup
    patient_group: BloodGroup
    antibody_screen_negative: bool
    patient_group_confirmed: bool
    unit_expires_at: datetime


def electronic_issue_refusal(facts: ElectronicIssueFacts, *, at: datetime) -> str | None:
    """Why electronic issue is refused, or ``None`` when it may proceed.

    Checks run from the component outwards: an expired or incompatible
    unit is refused on its own merits before the patient's screen and
    grouping history are even considered.
    """
    require_aware(at)
    require_aware(facts.unit_expires_at)
    if facts.component_type not in _CROSSMATCHED_COMPONENTS:
        return "electronic_issue_component"
    if at >= facts.unit_expires_at:
        return "component_expired"
    if not compatible(facts.unit_group, facts.patient_group, facts.component_type):
        return "group_incompatible"
    if not facts.antibody_screen_negative:
        return "antibody_screen_not_negative"
    if not facts.patient_group_confirmed:
        return "patient_group_unconfirmed"
    return None


def requires_crossmatch(component: ComponentType) -> bool:
    """Red cells and whole blood only; see the module docstring."""
    return component in _CROSSMATCHED_COMPONENTS
