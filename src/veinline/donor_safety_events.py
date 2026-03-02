"""Donor safety events and their follow-up chase.

Severity and imputability are derived by the taxonomy grading rules
at report time and stored; validation re-derives them, so a stored
row can never carry a grade its evidence does not earn. Site and
experience are snapshots of the donation, because rates by site and
by first-time/repeat must not move when later donations land. Each
event is then chased through recorded follow-up attempts until a
completing outcome ends the chase.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.donor_safety_taxonomy import (
    DonorEventType,
    DonorExperience,
    DonorSeverityGrade,
    assess_event,
    follow_up_due_at,
    normalise_evidence,
    normalise_risk_factors,
)
from veinline.failures import reject
from veinline.reactions import AlternativeCause, ImputabilityLevel
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_identifier,
    require_optional_identifier,
    require_text,
)


@dataclass(frozen=True)
class DonorSafetyEvent(Noted):
    """One donor adverse event, mirroring ``donor_safety_events``.

    Severity and imputability are derived by ``assess_event`` at
    report time and stored; validation re-derives them, so a stored
    row can never carry a grade its evidence does not earn. Site and
    experience are snapshots of the donation (or of the attempted
    donation when no donation row exists), because rates by site and
    by first-time/repeat must not move when later donations land.
    """

    event_id: str
    donor_id: str
    donation_id: str | None
    event_type: DonorEventType
    severity: DonorSeverityGrade
    imputability: ImputabilityLevel
    alternative_cause: AlternativeCause
    site_name: str
    experience: DonorExperience
    occurred_at: datetime
    reported_at: datetime
    onset_minutes: int
    symptoms: str
    treatment: str
    evidence: tuple[str, ...]
    risk_factors: tuple[str, ...]
    follow_up_due_at: datetime
    actor: str

    @property
    def is_severe(self) -> bool:
        return self.severity.is_severe


def validate_event(event: DonorSafetyEvent, *, now: datetime) -> DonorSafetyEvent:
    """Return a normalised event, refusing inconsistent records."""
    require_identifier(event.event_id, "event_id")
    require_identifier(event.donor_id, "donor_id")
    require_optional_identifier(event.donation_id, "donation_id")
    site_name = require_text(event.site_name, "site_name")
    symptoms = require_text(event.symptoms, "symptoms")
    require_text(event.actor, "actor")
    require_aware(event.occurred_at, message="occurred_at must carry a timezone")
    require_aware(event.reported_at, message="reported_at must carry a timezone")
    require_aware(event.follow_up_due_at, message="follow_up_due_at must carry a timezone")
    if event.reported_at < event.occurred_at:
        reject("reported_at cannot be before occurred_at", "reported_before_occurred")
    if event.reported_at > now:
        reject(f"reported_at {event.reported_at.isoformat()} is in the future",
               "future_reported_at")
    if event.onset_minutes < 0:
        reject("onset_minutes cannot be negative", "negative_onset_minutes")
    evidence = normalise_evidence(event.evidence)
    factors = normalise_risk_factors(event.risk_factors, event.event_type)
    if "first_time_donation" in factors \
            and event.experience is not DonorExperience.FIRST_TIME:
        reject("first_time_donation factor on a repeat donor event",
               "first_time_factor_on_repeat")
    assessed = assess_event(event.event_type, onset_minutes=event.onset_minutes,
                            evidence=evidence, alternative=event.alternative_cause)
    if assessed.severity is not event.severity:
        reject(f"severity {event.severity.value} does not match evidence "
               f"({assessed.severity.value})", "severity_evidence_mismatch")
    if assessed.imputability is not event.imputability:
        reject(f"imputability {event.imputability.value} does not match evidence "
               f"({assessed.imputability.value})", "imputability_evidence_mismatch")
    due = follow_up_due_at(event.event_type, event.severity, event.occurred_at)
    if event.follow_up_due_at != due:
        reject(f"follow_up_due_at must be {due.isoformat()} by policy",
               "follow_up_due_mismatch")
    return cleaned_record(event, event_id=require_identifier, donor_id=require_identifier,
                          donation_id=require_optional_identifier, site_name=site_name,
                          symptoms=symptoms, treatment=event.treatment.strip(),
                          evidence=evidence, risk_factors=factors,
                          actor=event.actor.strip())


class FollowUpMethod(ParseableEnum):
    PHONE = "phone"
    TEXT = "text"
    EMAIL = "email"
    LETTER = "letter"
    IN_PERSON = "in_person"


class FollowUpOutcome(ParseableEnum):
    RESOLVED = "resolved"
    IMPROVING = "improving"
    UNCHANGED = "unchanged"
    WORSENED = "worsened"
    REFERRED = "referred"
    UNREACHABLE = "unreachable"
    DECLINED = "declined"

    @property
    def completes(self) -> bool:
        """Resolved, or the donor declined further contact: chase ends."""
        return self in (FollowUpOutcome.RESOLVED, FollowUpOutcome.DECLINED)

    @property
    def needs_attention(self) -> bool:
        return self in (FollowUpOutcome.WORSENED, FollowUpOutcome.REFERRED)


@dataclass(frozen=True)
class DonorSafetyFollowUp(Noted):
    """One follow-up attempt, mirroring ``donor_safety_followups``."""

    followup_id: str
    event_id: str
    attempted_at: datetime
    method: FollowUpMethod
    outcome: FollowUpOutcome
    symptoms_resolved: bool
    next_due_at: datetime | None
    actor: str


def validate_follow_up(follow_up: DonorSafetyFollowUp, *, event: DonorSafetyEvent,
                       now: datetime) -> DonorSafetyFollowUp:
    """Return a normalised attempt, refusing incoherent chase records.

    A completing outcome carries no next chase and only ``resolved``
    may claim symptoms resolved; every other outcome must name when
    the donor is chased again, after this attempt.
    """
    require_identifier(follow_up.followup_id, "followup_id")
    require_identifier(follow_up.event_id, "event_id")
    require_text(follow_up.actor, "actor")
    require_aware(follow_up.attempted_at, message="attempted_at must carry a timezone")
    if follow_up.event_id.strip() != event.event_id:
        reject(f"follow-up is for {follow_up.event_id}, not {event.event_id}",
               "follow_up_event_mismatch")
    if follow_up.attempted_at < event.occurred_at:
        reject("attempted_at cannot be before the event occurred",
               "follow_up_before_event")
    if follow_up.attempted_at > now:
        reject(f"attempted_at {follow_up.attempted_at.isoformat()} is in the future",
               "future_attempted_at")
    resolved = follow_up.outcome is FollowUpOutcome.RESOLVED
    if follow_up.symptoms_resolved is not resolved:
        reject("symptoms_resolved must match a resolved outcome",
               "symptoms_resolved_mismatch")
    if follow_up.outcome.completes and follow_up.next_due_at is not None:
        reject("a completing follow-up has no next chase", "next_due_on_completed")
    if not follow_up.outcome.completes:
        if follow_up.next_due_at is None:
            reject("an open follow-up must name its next chase", "next_due_required")
        require_aware(follow_up.next_due_at, message="next_due_at must carry a timezone")
        if follow_up.next_due_at <= follow_up.attempted_at:
            reject("next_due_at must be after the attempt", "next_due_not_after_attempt")
    return cleaned_record(follow_up, followup_id=require_identifier,
                          event_id=require_identifier, actor=follow_up.actor.strip())


@dataclass(frozen=True)
class FollowUpState:
    """Where one event's chase stands at a moment."""

    event_id: str
    attempts: int
    completed: bool
    completed_at: datetime | None
    due_at: datetime
    overdue: bool
    last_outcome: FollowUpOutcome | None


def follow_up_state(event: DonorSafetyEvent,
                    attempts: tuple[DonorSafetyFollowUp, ...],
                    *, now: datetime) -> FollowUpState:
    """Derive completion and overdue from the attempt history.

    Completion is the first completing attempt; attempts recorded
    after it (the store refuses them) would not move it. An open
    event is overdue once its current chase date — the policy due
    date, then each attempt's ``next_due_at`` — has passed.
    """
    ordered = tuple(sorted(attempts, key=lambda a: (a.attempted_at, a.followup_id)))
    completing = next((a for a in ordered if a.outcome.completes), None)
    due_at = event.follow_up_due_at
    for attempt in ordered:
        if attempt.next_due_at is not None:
            due_at = attempt.next_due_at
    return FollowUpState(event_id=event.event_id, attempts=len(ordered),
                         completed=completing is not None,
                         completed_at=completing.attempted_at if completing else None,
                         due_at=due_at,
                         overdue=completing is None and now > due_at,
                         last_outcome=ordered[-1].outcome if ordered else None)
