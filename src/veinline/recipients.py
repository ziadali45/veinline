"""Recipients and transfusion records: the hospital end of the chain.

A recipient is an opaque reference only, exactly like an order line's
``patient_ref``: the service never stores patient names, so the
reference is the hospital's own identifier and the only link between
an issued unit and the person who received it. Antibody history is
kept as a flag plus the known specificities (named by the antigen
they target, reusing the order area's closed antigen list), because a
recipient who once formed an antibody needs antigen-negative units
for life even when today's screen is negative.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline.blood import BloodGroup
from veinline.failures import reject
from veinline.orders import normalise_antigens
from veinline.records import Noted, RecordedBy
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text

# No single bag exceeds this; a larger figure is a recording error,
# not a transfusion. The store additionally caps volume at the
# issued unit's own volume.
MAX_TRANSFUSION_VOLUME_ML = 1000


class TransfusionOutcome(ParseableEnum):
    COMPLETED = "completed"
    STOPPED = "stopped"
    ADVERSE_SUSPECTED = "adverse_suspected"


@dataclass(frozen=True)
class Recipient(Noted):
    recipient_ref: str
    blood_group: BloodGroup
    registered_at: datetime
    registered_by: str
    antibody_history: bool = False
    known_antibodies: tuple[str, ...] = ()


def validate_recipient(recipient: Recipient) -> Recipient:
    require_aware(recipient.registered_at)
    antibodies = normalise_antigens(recipient.known_antibodies)
    if antibodies and not recipient.antibody_history:
        reject("known antibodies require the antibody-history flag",
               "antibody_history_inconsistent")
    return replace(recipient, recipient_ref=require_identifier(recipient.recipient_ref,
                                                               "recipient_ref"),
                   registered_by=require_text(recipient.registered_by, "registered_by"),
                   known_antibodies=antibodies, notes=recipient.notes.strip())


@dataclass(frozen=True)
class TransfusionRecord(Noted, RecordedBy):
    """One issued unit transfused to one recipient at one hospital.

    ``hospital_id``, ``order_id``, ``issue_id`` and ``allocation_id``
    are derived from the issue records by the store, never supplied
    by the caller, so the record cannot claim a chain the issue
    paperwork does not support.
    """

    transfusion_id: str
    unit_id: str
    recipient_ref: str
    hospital_id: str
    order_id: str
    issue_id: str
    allocation_id: str
    transfused_at: datetime
    outcome: TransfusionOutcome
    volume_ml: int


def validate_transfusion(record: TransfusionRecord) -> TransfusionRecord:
    require_aware(record.transfused_at)
    require_int_range(record.volume_ml, "transfusion_volume_ml", minimum=1,
                      maximum=MAX_TRANSFUSION_VOLUME_ML,
                      message=f"volume {record.volume_ml}ml outside "
                              f"1..{MAX_TRANSFUSION_VOLUME_ML}")
    notes = record.notes.strip()
    if record.outcome is not TransfusionOutcome.COMPLETED and not notes:
        # A stopped or suspected-adverse transfusion without a reason
        # is useless to haemovigilance follow-up.
        reject(f"a {record.outcome.value} transfusion requires notes",
               "outcome_notes_required")
    ident = require_identifier
    return replace(record, transfusion_id=ident(record.transfusion_id, "transfusion_id"),
                   unit_id=ident(record.unit_id, "unit_id"),
                   recipient_ref=ident(record.recipient_ref, "recipient_ref"),
                   hospital_id=ident(record.hospital_id, "hospital_id"),
                   order_id=ident(record.order_id, "order_id"),
                   issue_id=ident(record.issue_id, "issue_id"),
                   allocation_id=ident(record.allocation_id, "allocation_id"),
                   recorded_by=require_text(record.recorded_by, "recorded_by"), notes=notes)
