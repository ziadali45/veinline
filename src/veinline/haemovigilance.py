"""Haemovigilance: adverse transfusion reactions and recall rules.

An adverse event is reported by a hospital against one issued unit,
investigated by the service, and concluded with findings and a final
imputability. The recall decision is a pure function of the event:
which imputability/severity/reaction combinations put sibling units
from the same donation into quarantine is policy, stated here once.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline.failures import reject
from veinline.reactions import ReactionSeverity
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    ensure_transition,
    parse_enum,
    require_identifier,
    require_text,
)


class OnsetTiming(ParseableEnum):
    """When symptoms began relative to the transfusion."""

    IMMEDIATE = "immediate"
    DELAYED = "delayed"


# Not a ParseableEnum: the parse field is "reaction_type", matching
# the stored column, not the class-derived "adverse_reaction_type".
class AdverseReactionType(ParseableEnum):
    FEBRILE = "febrile"
    ALLERGIC = "allergic"
    HAEMOLYTIC = "haemolytic"
    TRALI = "trali"
    TACO = "taco"
    BACTERIAL = "bacterial"
    OTHER = "other"

    @classmethod
    def parse(cls, text: str) -> AdverseReactionType:
        return parse_enum(cls, text, field="reaction_type")


class Imputability(ParseableEnum):
    """How strongly the transfusion is blamed for the reaction."""

    DEFINITE = "definite"
    PROBABLE = "probable"
    POSSIBLE = "possible"
    UNLIKELY = "unlikely"
    EXCLUDED = "excluded"


class EventOutcome(ParseableEnum):
    RECOVERED = "recovered"
    RECOVERING = "recovering"
    SEQUELAE = "sequelae"
    FATAL = "fatal"
    UNKNOWN = "unknown"


class InvestigationStatus(ParseableEnum):
    REPORTED = "reported"
    UNDER_INVESTIGATION = "under_investigation"
    CONCLUDED = "concluded"


# An investigation opens before it concludes; a concluded event is
# closed history and never reopens under the same identity.
INVESTIGATION_TRANSITIONS: dict[InvestigationStatus, frozenset[InvestigationStatus]] = {
    InvestigationStatus.REPORTED: frozenset({InvestigationStatus.UNDER_INVESTIGATION}),
    InvestigationStatus.UNDER_INVESTIGATION: frozenset({InvestigationStatus.CONCLUDED}),
    InvestigationStatus.CONCLUDED: frozenset(),
}


@dataclass(frozen=True)
class AdverseEvent:
    """One hospital report against one issued unit.

    Field order mirrors the ``adverse_events`` columns so the record
    renders to storage and reads back through the shared helpers.
    """

    event_id: str
    unit_id: str
    hospital_id: str
    reported_at: datetime
    onset_timing: OnsetTiming
    reaction_type: AdverseReactionType
    severity: ReactionSeverity
    imputability: Imputability
    outcome: EventOutcome
    description: str
    status: InvestigationStatus = InvestigationStatus.REPORTED
    findings: str = ""
    concluded_at: datetime | None = None

    @property
    def is_concluded(self) -> bool:
        return self.status is InvestigationStatus.CONCLUDED

    def transition_to(self, target: InvestigationStatus) -> AdverseEvent:
        ensure_transition(self.status, target, INVESTIGATION_TRANSITIONS,
                          entity="adverse_event")
        return replace(self, status=target)


def validate_adverse_event(event: AdverseEvent, *, now: datetime) -> AdverseEvent:
    """Return a normalised event, refusing inconsistent records."""
    require_identifier(event.event_id, "event_id")
    require_identifier(event.unit_id, "unit_id")
    require_identifier(event.hospital_id, "hospital_id")
    description = require_text(event.description, "description")
    require_aware(event.reported_at, message="reported_at must carry a timezone")
    # A death is the gravest severity by definition; recording it as
    # mild or moderate would hide it from every severity chase list.
    if event.outcome is EventOutcome.FATAL and event.severity is not ReactionSeverity.SEVERE:
        reject("a fatal outcome must be recorded as severe", "fatal_outcome_not_severe")
    if event.is_concluded:
        if not event.findings.strip():
            reject("a concluded event must record its findings", "findings_required")
        if event.concluded_at is None:
            reject("a concluded event must record when it concluded", "concluded_at_required")
        require_aware(event.concluded_at, message="concluded_at must carry a timezone")
        if event.concluded_at < event.reported_at:
            reject("concluded_at cannot be before reported_at", "concluded_before_reported")
    elif event.concluded_at is not None:
        reject("only a concluded event carries concluded_at", "concluded_at_on_open_event")
    # Checked after the conclusion ordering above, so a conclusion
    # backdated before its report reports that, not a future report.
    if event.reported_at > now:
        reject(f"reported_at {event.reported_at.isoformat()} is in the future",
               "future_reported_at")
    return replace(event, event_id=event.event_id.strip(), unit_id=event.unit_id.strip(),
                   hospital_id=event.hospital_id.strip(), description=description,
                   findings=event.findings.strip())


@dataclass(frozen=True)
class RecallDecision:
    """Whether sibling units are recalled, with a stable reason code."""

    required: bool
    reason: str


# Reaction types whose cause can sit in the donation itself (donor
# antibody, bacterial contamination, incompatible material), so
# sibling components share the risk. Febrile, allergic, and TACO
# reactions are recipient-side: quarantining siblings protects no one.
_PRODUCT_REACTIONS = frozenset({
    AdverseReactionType.HAEMOLYTIC, AdverseReactionType.TRALI,
    AdverseReactionType.BACTERIAL,
})
_BLAMED = frozenset({Imputability.DEFINITE, Imputability.PROBABLE})


def recall_decision(event: AdverseEvent) -> RecallDecision:
    """Decide sibling-unit recall from imputability, type, severity.

    Definite/probable product-side reactions always recall; a merely
    possible one recalls only when severe, as a precaution while the
    investigation runs. An unclassified (``other``) severe reaction
    recalls on any live imputability because its mechanism is by
    definition not yet known to be recipient-side. Unlikely/excluded
    never recalls: the transfusion has been cleared.
    """
    kind, blame = event.reaction_type, event.imputability
    severe = event.severity is ReactionSeverity.SEVERE
    if blame in (Imputability.UNLIKELY, Imputability.EXCLUDED):
        return RecallDecision(False, f"imputability_{blame.value}")
    if kind in _PRODUCT_REACTIONS:
        if blame in _BLAMED:
            return RecallDecision(True, f"{blame.value}_{kind.value}")
        if severe:
            return RecallDecision(True, f"possible_severe_{kind.value}")
        return RecallDecision(False, f"possible_non_severe_{kind.value}")
    if kind is AdverseReactionType.OTHER:
        reason = f"{blame.value}_severe_other" if severe else "other_not_severe"
        return RecallDecision(severe, reason)
    return RecallDecision(False, f"recipient_side_{kind.value}")


@dataclass(frozen=True)
class Recall:
    """One initiated sibling-unit recall, mirroring ``recalls``."""

    recall_id: str
    event_id: str
    initiated_at: datetime
    initiated_by: str
    reason: str


@dataclass(frozen=True)
class RecalledUnit:
    """One quarantined sibling, mirroring ``recall_units``.

    ``allocation_id``/``order_id``/``hospital_id`` record the
    reservation the quarantine cancelled, when the sibling was
    reserved; they are the affected order and hospital to notify.
    """

    recall_id: str
    unit_id: str
    previous_status: str
    quarantined_at: datetime
    allocation_id: str | None = None
    order_id: str | None = None
    hospital_id: str | None = None
