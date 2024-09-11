"""Factories for the donations area tests, seeded through real creators."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from conftest import ACTOR, NOW, TODAY
from veinline.assessment_store import (
    AssessmentOutcome,
    lift_deferral,
    record_assessment,
    record_deferral,
)
from veinline.deferrals import DeferralKind, DonorDeferral
from veinline.donation_store import DonationStore
from veinline.donations import Donation, DonationKind, DonationType
from veinline.reaction_store import record_reaction
from veinline.reactions import DonorReaction, ReactionSeverity, ReactionType
from veinline.session_store import SessionStore
from veinline.sessions import CollectionSession, SessionStatus
from veinline.store import Store

COLLECTED_AT = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def make_session(
    session_id: str = "S-1",
    *,
    site_name: str = "North Hall",
    day: date = date(2026, 12, 20),
    start_hour: int = 9,
    end_hour: int = 17,
    capacity: int = 40,
    status: SessionStatus = SessionStatus.PLANNED,
) -> CollectionSession:
    starts = datetime(day.year, day.month, day.day, start_hour, tzinfo=timezone.utc)
    ends = datetime(day.year, day.month, day.day, end_hour, tzinfo=timezone.utc)
    return CollectionSession(session_id, site_name, day, starts, ends, capacity, ACTOR, status)


def open_session(store: Store, session: CollectionSession) -> CollectionSession:
    sessions = SessionStore(store)
    sessions.create_session(session, actor=ACTOR)
    return sessions.transition_session(session.session_id, SessionStatus.OPEN, actor=ACTOR)


def collect(
    store: Store,
    donation_id: str = "DON-1",
    *,
    donor_id: str = "D-1",
    donation_type: DonationType = DonationType.WHOLE_BLOOD,
    collected_at: datetime = COLLECTED_AT,
    volume_ml: int = 450,
    haemoglobin_g_l: int = 140,
    session_id: str | None = None,
    notes: str = "",
) -> Donation:
    return DonationStore(store).collect_donation(
        donation_id,
        donor_id,
        donation_type,
        collected_at,
        volume_ml=volume_ml,
        haemoglobin_g_l=haemoglobin_g_l,
        actor=ACTOR,
        session_id=session_id,
        notes=notes,
        now=NOW,
    )


def collect_on(
    store: Store,
    donation_id: str,
    day: date,
    *,
    donor_id: str = "D-1",
    donation_type: DonationType = DonationType.WHOLE_BLOOD,
    volume_ml: int = 450,
    session_id: str | None = None,
) -> Donation:
    moment = datetime(day.year, day.month, day.day, 10, 0, tzinfo=timezone.utc)
    return collect(
        store,
        donation_id,
        donor_id=donor_id,
        donation_type=donation_type,
        collected_at=moment,
        volume_ml=volume_ml,
        session_id=session_id,
    )


_REACTION = DonorReaction(
    "R-1",
    "D-1",
    ReactionType.VASOVAGAL,
    ReactionSeverity.MILD,
    COLLECTED_AT,
    "felt faint",
    donation_id=None,
)


def make_reaction(reaction_id: str = "R-1", **overrides: object) -> DonorReaction:
    return replace(_REACTION, reaction_id=reaction_id, **overrides)  # type: ignore[arg-type]


_DEFERRAL = DonorDeferral(
    "DEF-1",
    "D-1",
    DeferralKind.TEMPORARY,
    "recent travel",
    TODAY,
    ACTOR,
    deferred_until=TODAY + timedelta(days=30),
)


def make_deferral(deferral_id: str = "DEF-1", **overrides: object) -> DonorDeferral:
    return replace(_DEFERRAL, deferral_id=deferral_id, **overrides)  # type: ignore[arg-type]


def assess(
    store: Store,
    assessment_id: str = "A-1",
    *,
    donor_id: str = "D-1",
    on: date = TODAY,
    kind: DonationKind = DonationKind.WHOLE_BLOOD,
    haemoglobin_g_l: int = 140,
    actor: str = ACTOR,
) -> AssessmentOutcome:
    return record_assessment(
        store,
        assessment_id,
        donor_id,
        on,
        kind,
        haemoglobin_g_l=haemoglobin_g_l,
        actor=actor,
    )


def defer(store: Store, deferral: DonorDeferral, *, actor: str = ACTOR) -> DonorDeferral:
    return record_deferral(store, deferral, actor=actor)


def lift(store: Store, deferral_id: str, *, on: date = TODAY, actor: str = ACTOR) -> DonorDeferral:
    return lift_deferral(store, deferral_id, on=on, actor=actor)


def react(store: Store, reaction: DonorReaction, *, actor: str = ACTOR) -> DonorReaction:
    return record_reaction(store, reaction, actor=actor, now=NOW)
