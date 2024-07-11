"""Factories for the donations area tests, seeded through real creators."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from conftest import ACTOR, NOW, TODAY, run_cli
from veinline.assessment_store import (
    AssessmentOutcome,
    lift_deferral,
    record_assessment,
    record_deferral,
)
from veinline.deferrals import DeferralKind, DonorDeferral
from veinline.donation_store import collect_donation
from veinline.donations import Donation, DonationKind, DonationType
from veinline.reaction_store import record_reaction
from veinline.reactions import DonorReaction, ReactionSeverity, ReactionType
from veinline.session_store import create_session, transition_session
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
    create_session(store, session, actor=ACTOR)
    return transition_session(store, session.session_id, SessionStatus.OPEN, actor=ACTOR)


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
    return collect_donation(
        store,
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


def make_reaction(
    reaction_id: str = "R-1",
    *,
    donor_id: str = "D-1",
    donation_id: str | None = None,
    reaction_type: ReactionType = ReactionType.VASOVAGAL,
    severity: ReactionSeverity = ReactionSeverity.MILD,
    occurred_at: datetime = COLLECTED_AT,
    symptoms: str = "felt faint",
    follow_up_required: bool = False,
) -> DonorReaction:
    return DonorReaction(
        reaction_id,
        donor_id,
        reaction_type,
        severity,
        occurred_at,
        symptoms,
        donation_id=donation_id,
        follow_up_required=follow_up_required,
    )


def make_deferral(
    deferral_id: str = "DEF-1",
    *,
    donor_id: str = "D-1",
    kind: DeferralKind = DeferralKind.TEMPORARY,
    reason: str = "recent travel",
    recorded_on: date = TODAY,
    deferred_until: date | None = TODAY + timedelta(days=30),
) -> DonorDeferral:
    return DonorDeferral(
        deferral_id,
        donor_id,
        kind,
        reason,
        recorded_on,
        ACTOR,
        deferred_until=deferred_until,
    )


def cli_json(db_path: Path, *argv: str) -> tuple[int, dict[str, object]]:
    code, text = run_cli(db_path, "--json", *argv)
    payload: dict[str, object] = json.loads(text)
    return code, payload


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
