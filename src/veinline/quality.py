"""Quality management: nonconformances, CAPA, controlled documents.

A nonconformance is anything that did not go as the procedure said:
a mislabelled sample, a fridge excursion handled late, a dispatch
error. It is investigated to a root cause, answered with corrective
and preventive actions (CAPA), and closed only when those actions
are verified effective. Controlled documents carry the procedures
themselves, versioned, with a review date that must not slip.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime

from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    ensure_transition,
    parse_enum,
    require_identifier,
    require_optional_identifier,
    require_text,
)


class QualityArea(ParseableEnum):
    COLLECTION = "collection"
    TESTING = "testing"
    INVENTORY = "inventory"
    DISPATCH = "dispatch"
    CLINICAL = "clinical"
    OTHER = "other"

    @classmethod
    def parse(cls, text: str) -> QualityArea:
        return parse_enum(cls, text, field="area")


class NonconformanceSeverity(ParseableEnum):
    MINOR = "minor"
    MAJOR = "major"
    CRITICAL = "critical"

    @classmethod
    def parse(cls, text: str) -> NonconformanceSeverity:
        return parse_enum(cls, text, field="severity")


class NonconformanceStatus(ParseableEnum):
    OPEN = "open"
    UNDER_INVESTIGATION = "under_investigation"
    CAPA_PLANNED = "capa_planned"
    CLOSED = "closed"


# Investigation comes before closure: an open report cannot jump
# straight to closed, and a closed one is history that never reopens
# under the same identity (a recurrence is a new nonconformance
# linked back to it). Planning CAPA is allowed straight from open
# when the root cause is already plain, for example a known typo in
# a form that only needs correcting and reissuing.
NONCONFORMANCE_TRANSITIONS: dict[NonconformanceStatus, frozenset[NonconformanceStatus]] = {
    NonconformanceStatus.OPEN: frozenset({
        NonconformanceStatus.UNDER_INVESTIGATION, NonconformanceStatus.CAPA_PLANNED}),
    NonconformanceStatus.UNDER_INVESTIGATION: frozenset({
        NonconformanceStatus.CAPA_PLANNED, NonconformanceStatus.CLOSED}),
    NonconformanceStatus.CAPA_PLANNED: frozenset({NonconformanceStatus.CLOSED}),
    NonconformanceStatus.CLOSED: frozenset(),
}


@dataclass(frozen=True)
class Nonconformance:
    """One reported deviation, from report to verified closure."""

    nonconformance_id: str
    area: QualityArea
    severity: NonconformanceSeverity
    description: str
    reported_at: datetime
    reported_by: str
    status: NonconformanceStatus = NonconformanceStatus.OPEN
    root_cause: str = ""
    linked_entity_type: str | None = None
    linked_entity_id: str | None = None
    closed_at: datetime | None = None

    @property
    def is_closed(self) -> bool:
        return self.status is NonconformanceStatus.CLOSED

    def transition_to(self, target: NonconformanceStatus) -> Nonconformance:
        ensure_transition(self.status, target, NONCONFORMANCE_TRANSITIONS,
                          entity="nonconformance")
        return replace(self, status=target)


def validate_nonconformance(record: Nonconformance) -> Nonconformance:
    """Return a normalised nonconformance, refusing inconsistent state."""
    require_aware(record.reported_at, message="reported_at must carry a timezone")
    if (record.linked_entity_type is None) != (record.linked_entity_id is None):
        reject("linked entity type and id are recorded together or not at all",
               "linked_entity_incomplete")
    # Actions planned or a closure claimed without a root cause are
    # guesswork dressed as a quality record; the investigation has
    # to say why it happened before either is allowed.
    if record.status in (NonconformanceStatus.CAPA_PLANNED, NonconformanceStatus.CLOSED) \
            and not record.root_cause.strip():
        reject("a root cause is required before CAPA is planned or the record closes",
               "root_cause_required")
    if record.is_closed:
        if record.closed_at is None:
            reject("a closed nonconformance records when it closed", "closed_at_required")
        require_aware(record.closed_at, message="closed_at must carry a timezone")
        if record.closed_at < record.reported_at:
            reject("closed_at cannot be before reported_at", "closed_before_reported")
    elif record.closed_at is not None:
        reject("only a closed nonconformance carries closed_at", "closed_at_on_open_record")
    return replace(
        record,
        nonconformance_id=require_identifier(record.nonconformance_id, "nonconformance_id"),
        description=require_text(record.description, "description"),
        reported_by=require_text(record.reported_by, "reported_by"),
        root_cause=record.root_cause.strip(),
        linked_entity_type=require_optional_identifier(record.linked_entity_type,
                                                       "linked_entity_type"),
        linked_entity_id=require_optional_identifier(record.linked_entity_id, "linked_entity_id"),
    )


class CapaKind(ParseableEnum):
    CORRECTIVE = "corrective"
    PREVENTIVE = "preventive"

    @classmethod
    def parse(cls, text: str) -> CapaKind:
        return parse_enum(cls, text, field="capa_kind")


class CapaStatus(ParseableEnum):
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    VERIFIED = "verified"


# Done is not finished: an action counts only once somebody has
# checked it worked, which is the separate verified step. A small
# action may go planned -> done without an in-progress spell.
CAPA_TRANSITIONS: dict[CapaStatus, frozenset[CapaStatus]] = {
    CapaStatus.PLANNED: frozenset({CapaStatus.IN_PROGRESS, CapaStatus.DONE}),
    CapaStatus.IN_PROGRESS: frozenset({CapaStatus.DONE}),
    CapaStatus.DONE: frozenset({CapaStatus.VERIFIED}),
    CapaStatus.VERIFIED: frozenset(),
}


@dataclass(frozen=True)
class CapaAction:
    """One corrective or preventive action answering a nonconformance."""

    capa_id: str
    nonconformance_id: str
    kind: CapaKind
    description: str
    owner: str
    due_date: date
    status: CapaStatus = CapaStatus.PLANNED
    effectiveness_check: str = ""
    completed_at: datetime | None = None
    verified_at: datetime | None = None
    verified_by: str = ""

    def transition_to(self, target: CapaStatus) -> CapaAction:
        ensure_transition(self.status, target, CAPA_TRANSITIONS, entity="capa")
        return replace(self, status=target)

    def is_overdue(self, on: date) -> bool:
        """Past due and not yet verified effective.

        A done-but-unverified action is still overdue: the due date
        promised a checked fix, not merely a finished task.
        """
        return self.status is not CapaStatus.VERIFIED and self.due_date < on

    def days_overdue(self, on: date) -> int:
        return max(0, (on - self.due_date).days) if self.is_overdue(on) else 0


def validate_capa_action(action: CapaAction) -> CapaAction:
    """Return a normalised CAPA action, refusing inconsistent state."""
    finished = action.status in (CapaStatus.DONE, CapaStatus.VERIFIED)
    if finished and action.completed_at is None:
        reject("a done CAPA action records when it completed", "completed_at_required")
    if not finished and action.completed_at is not None:
        reject("only a done CAPA action carries completed_at", "completed_at_on_open_action")
    if action.completed_at is not None:
        require_aware(action.completed_at, message="completed_at must carry a timezone")
    if action.status is CapaStatus.VERIFIED:
        if not action.effectiveness_check.strip():
            reject("verification records how effectiveness was checked",
                   "effectiveness_check_required")
        if action.verified_at is None or not action.verified_by.strip():
            reject("verification records who checked, and when", "verified_by_required")
        require_aware(action.verified_at, message="verified_at must carry a timezone")
        if action.completed_at is not None and action.verified_at < action.completed_at:
            reject("verified_at cannot be before completed_at", "verified_before_completed")
    elif action.verified_at is not None or action.verified_by.strip():
        reject("only a verified CAPA action carries verification details",
               "verification_on_unverified_action")
    return replace(
        action,
        capa_id=require_identifier(action.capa_id, "capa_id"),
        nonconformance_id=require_identifier(action.nonconformance_id, "nonconformance_id"),
        description=require_text(action.description, "description"),
        owner=require_text(action.owner, "owner"),
        effectiveness_check=action.effectiveness_check.strip(),
        verified_by=action.verified_by.strip(),
    )
