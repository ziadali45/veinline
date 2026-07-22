"""Adverse donor reactions and their follow-up rules.

The bedside donor-reaction log: reaction type and severity, the
record itself, and validation with its follow-up chase. Recipient
transfusion-reaction workups live in ``veinline.reactions``; the
public names here are re-exported
from ``veinline.reactions`` so existing callers keep working.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum

from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    parse_enum,
    require_identifier,
    require_optional_identifier,
    require_text,
)


class ReactionType(ParseableEnum):
    VASOVAGAL = "vasovagal"
    HAEMATOMA = "haematoma"
    CITRATE_REACTION = "citrate_reaction"
    NERVE_INJURY = "nerve_injury"
    ALLERGIC = "allergic"
    OTHER = "other"


# Not a ParseableEnum: its established parse field is "severity",
# not the class-derived "reaction_severity".
class ReactionSeverity(Enum):
    MILD = "mild"
    MODERATE = "moderate"
    SEVERE = "severe"

    @classmethod
    def parse(cls, text: str) -> ReactionSeverity:
        return parse_enum(cls, text, field="severity")


# Days after the reaction by which follow-up contact is due; severe
# reactions are chased first.
FOLLOW_UP_DUE_AFTER_DAYS: dict[ReactionSeverity, int] = {
    ReactionSeverity.SEVERE: 1, ReactionSeverity.MODERATE: 3, ReactionSeverity.MILD: 7,
}


@dataclass(frozen=True)
class DonorReaction:
    reaction_id: str
    donor_id: str
    reaction_type: ReactionType
    severity: ReactionSeverity
    occurred_at: datetime
    symptoms: str
    donation_id: str | None = None
    treatment: str = ""
    resolved_at: datetime | None = None
    follow_up_required: bool = False
    follow_up_notes: str = ""

    @property
    def is_resolved(self) -> bool:
        return self.resolved_at is not None

    @property
    def needs_follow_up(self) -> bool:
        """Open follow-up: flagged for it, or severe, and unresolved."""
        severe = self.severity is ReactionSeverity.SEVERE
        return not self.is_resolved and (self.follow_up_required or severe)

    def follow_up_due_at(self) -> datetime:
        return self.occurred_at + timedelta(days=FOLLOW_UP_DUE_AFTER_DAYS[self.severity])

    def is_follow_up_due(self, now: datetime) -> bool:
        return self.needs_follow_up and now >= self.follow_up_due_at()


def validate_reaction(reaction: DonorReaction, *, now: datetime) -> DonorReaction:
    """Return a normalised reaction, refusing inconsistent records."""
    require_identifier(reaction.reaction_id, "reaction_id")
    require_identifier(reaction.donor_id, "donor_id")
    require_optional_identifier(reaction.donation_id, "donation_id")
    require_text(reaction.symptoms, "symptoms")
    require_aware(reaction.occurred_at, message="occurred_at must carry a timezone")
    if reaction.occurred_at > now:
        message = f"occurred_at {reaction.occurred_at.isoformat()} is in the future"
        reject(message, "future_occurred_at")
    if reaction.resolved_at is not None and reaction.resolved_at < reaction.occurred_at:
        reject("resolved_at cannot be before occurred_at", "resolved_before_occurred")
    # A severe reaction without planned follow-up would fall out of
    # every chase list, so the flag is mandatory at that severity.
    if reaction.severity is ReactionSeverity.SEVERE and not reaction.follow_up_required:
        reject("a severe reaction requires follow-up", "severe_reaction_needs_follow_up")
    donation_id = reaction.donation_id.strip() if reaction.donation_id else None
    return replace(reaction, reaction_id=reaction.reaction_id.strip(),
                   donor_id=reaction.donor_id.strip(), symptoms=reaction.symptoms.strip(),
                   treatment=reaction.treatment.strip(), donation_id=donation_id,
                   follow_up_notes=reaction.follow_up_notes.strip())
