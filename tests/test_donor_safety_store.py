"""Donor-safety store: snapshots, chase, summary denominators."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import ACTOR, TODAY, make_donor, refused
from test_donor_safety_domain import make_event, make_follow_up
from veinline import donor_safety as ds
from veinline.donor_safety_store import DonorSafetyStore
from veinline.store import Store
from veinline.timeutil import format_datetime

DEC_1 = datetime(2026, 12, 1, tzinfo=timezone.utc)
JAN_1 = datetime(2027, 1, 1, tzinfo=timezone.utc)
COLLECTED = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def seed_session(store: Store, session_id: str, site_name: str) -> None:
    store.execute(
        "INSERT INTO collection_sessions (session_id, site_name, session_date,"
        " starts_at, ends_at, capacity, lead_actor) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (session_id, site_name, "2026-12-20", format_datetime(COLLECTED),
         format_datetime(COLLECTED + timedelta(hours=6)), 40, ACTOR))


def seed_donation_row(store: Store, donation_id: str, donor_id: str, *,
                      session_id: str | None = None,
                      collected_at: datetime = COLLECTED,
                      donation_type: str = "whole_blood") -> None:
    if not store.exists("SELECT 1 FROM donors WHERE donor_id = ?", (donor_id,)):
        store.add_donor(make_donor(donor_id), actor=ACTOR, today=TODAY)
    store.execute(
        "INSERT INTO donations (donation_id, donor_id, session_id, donation_type,"
        " blood_group, collected_at, volume_ml) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (donation_id, donor_id, session_id, donation_type, "O-",
         format_datetime(collected_at), 450))


def linked_event(event_id: str = "EV-1", **overrides: object) -> ds.DonorSafetyEvent:
    event = make_event(event_id, occurred_at=COLLECTED + timedelta(minutes=20),
                       site_name="")
    return replace(event, **overrides)  # type: ignore[arg-type]


def test_record_derives_site_and_experience_and_audits(store: Store) -> None:
    seed_session(store, "SES-1", "Cairo centre")
    seed_donation_row(store, "DON-0", "D-1",
                      collected_at=COLLECTED - timedelta(days=90))
    seed_donation_row(store, "DON-1", "D-1", session_id="SES-1")
    safety = DonorSafetyStore(store)
    stored = safety.record_event(linked_event(), actor=ACTOR,
                                 now=COLLECTED + timedelta(days=1))
    assert stored.site_name == "Cairo centre"
    assert stored.experience is ds.DonorExperience.REPEAT
    assert stored.actor == ACTOR
    audit = store.query_one(
        "SELECT actor, action, entity_type FROM audit_log"
        " WHERE action = 'donor_safety.report'")
    assert audit is not None
    assert (audit["actor"], audit["entity_type"]) == (ACTOR, "donor_safety")
    refused("duplicate_donor_safety_event", lambda: safety.record_event(
        linked_event(), actor=ACTOR, now=COLLECTED + timedelta(days=1)))


def test_first_time_derivation(store: Store) -> None:
    seed_session(store, "SES-1", "Giza site")
    seed_donation_row(store, "DON-1", "D-1", session_id="SES-1")
    stored = DonorSafetyStore(store).record_event(
        linked_event(), actor=ACTOR, now=COLLECTED + timedelta(days=1))
    assert stored.experience is ds.DonorExperience.FIRST_TIME
    assert stored.site_name == "Giza site"


def test_record_refusals(store: Store) -> None:
    seed_session(store, "SES-1", "Cairo centre")
    seed_donation_row(store, "DON-1", "D-1", session_id="SES-1")
    seed_donation_row(store, "DON-2", "D-2", session_id="SES-1")
    safety = DonorSafetyStore(store)
    now = COLLECTED + timedelta(days=60)
    refused("donor_safety_site_mismatch", lambda: safety.record_event(
        linked_event(site_name="Elsewhere"), actor=ACTOR, now=now))
    refused("donor_safety_donation_mismatch", lambda: safety.record_event(
        linked_event(donation_id="DON-2"), actor=ACTOR, now=now))
    citrate = make_event("EV-C", event_type=ds.DonorEventType.CITRATE_TOXICITY,
                         evidence=("calcium_response",), onset_minutes=30,
                         occurred_at=COLLECTED + timedelta(minutes=40),
                         site_name="")
    refused("citrate_requires_apheresis", lambda: safety.record_event(
        citrate, actor=ACTOR, now=now))
    late = linked_event(occurred_at=COLLECTED + timedelta(days=46),
                        reported_at=COLLECTED + timedelta(days=47),
                        follow_up_due_at=COLLECTED + timedelta(days=48))
    refused("donor_safety_event_outside_donation_window",
            lambda: safety.record_event(late, actor=ACTOR, now=now))
    refused("donor_not_found", lambda: safety.record_event(
        linked_event(donor_id="D-9", donation_id=None, site_name="Cairo centre"),
        actor=ACTOR, now=now))


def test_unlinked_event_keeps_stated_snapshot(store: Store) -> None:
    store.add_donor(make_donor("D-1"), actor=ACTOR, today=TODAY)
    event = make_event(occurred_at=COLLECTED, site_name="Mobile unit 4")
    stored = DonorSafetyStore(store).record_event(
        replace(event, donation_id=None), actor=ACTOR,
        now=COLLECTED + timedelta(days=1))
    assert stored.donation_id is None
    assert stored.site_name == "Mobile unit 4"
    assert stored.experience is ds.DonorExperience.FIRST_TIME


def test_follow_up_lifecycle_and_overdue(store: Store) -> None:
    store.add_donor(make_donor("D-1"), actor=ACTOR, today=TODAY)
    safety = DonorSafetyStore(store)
    event = safety.record_event(
        replace(make_event(occurred_at=COLLECTED), donation_id=None),
        actor=ACTOR, now=COLLECTED + timedelta(days=1))
    assert event.follow_up_due_at == COLLECTED + timedelta(days=2)
    overdue = safety.overdue_events(now=COLLECTED + timedelta(days=3))
    assert [item.event_id for item, _ in overdue] == ["EV-1"]
    attempt = replace(make_follow_up(ds.FollowUpOutcome.UNREACHABLE, days=3,
                                     next_due_days=4),
                      attempted_at=COLLECTED + timedelta(days=3),
                      next_due_at=COLLECTED + timedelta(days=7))
    stored, state = safety.record_follow_up(
        attempt, actor=ACTOR, now=COLLECTED + timedelta(days=3))
    assert stored.actor == ACTOR and not state.completed and not state.overdue
    assert safety.overdue_events(now=COLLECTED + timedelta(days=3)) == ()
    resolved = replace(make_follow_up(ds.FollowUpOutcome.RESOLVED, days=5),
                       followup_id="FU-2",
                       attempted_at=COLLECTED + timedelta(days=5))
    _, done = safety.record_follow_up(resolved, actor=ACTOR,
                                      now=COLLECTED + timedelta(days=5))
    assert done.completed and done.attempts == 2
    refused("follow_up_already_completed", lambda: safety.record_follow_up(
        replace(resolved, followup_id="FU-3"), actor=ACTOR,
        now=COLLECTED + timedelta(days=6)))
    audit = store.query(
        "SELECT action FROM audit_log WHERE action = 'donor_safety.followup'")
    assert len(audit) == 2


def seed_summary_world(store: Store) -> DonorSafetyStore:
    seed_session(store, "SES-C", "Cairo centre")
    seed_session(store, "SES-G", "Giza site")
    seed_donation_row(store, "DON-PRIOR", "D-1",
                      collected_at=datetime(2026, 11, 10, 10, tzinfo=timezone.utc))
    seed_donation_row(store, "DON-1", "D-1", session_id="SES-C")
    seed_donation_row(store, "DON-2", "D-2", session_id="SES-C")
    seed_donation_row(store, "DON-3", "D-3", session_id="SES-G")
    seed_donation_row(store, "DON-4", "D-4")
    safety = DonorSafetyStore(store)
    now = COLLECTED + timedelta(days=2)
    safety.record_event(replace(linked_event("EV-1", donor_id="D-2",
                                             donation_id="DON-2"),
                                risk_factors=("young_donor",)),
                        actor=ACTOR, now=now)
    severe = make_event("EV-2", event_type=ds.DonorEventType.HAEMATOMA,
                        evidence=("hospitalisation", "imaging_confirmed"),
                        onset_minutes=180,
                        occurred_at=COLLECTED + timedelta(hours=3), site_name="")
    safety.record_event(replace(severe, donation_id="DON-1",
                                risk_factors=("needle_repositioning",)),
                        actor=ACTOR, now=now)
    return safety


def test_summary_exact_denominators_and_rates(store: Store) -> None:
    safety = seed_summary_world(store)
    summary = safety.summary(DEC_1, JAN_1, now=COLLECTED + timedelta(days=10))
    assert summary.donations == 4
    assert (summary.total_events, summary.severe_events) == (2, 1)
    assert summary.overall_rate == Fraction(5000)
    by_site = {cell.key: cell for cell in summary.by_site}
    assert by_site["Cairo centre"].rate == Fraction(10000)
    assert by_site["Giza site"].rate == Fraction(0)
    assert by_site["unassigned"].donations == 1
    by_experience = {cell.key: cell for cell in summary.by_experience}
    assert by_experience["first_time"].rate == Fraction(10000, 3)
    assert by_experience["repeat"].rate == Fraction(10000)
    by_type = {cell.key: cell for cell in summary.by_type}
    assert by_type["vasovagal"].rate == Fraction(2500)
    assert by_type["haematoma"].severe_events == 1
    assert summary.alert_types == ("vasovagal", "haematoma")
    assert summary.severe_event_ids == ("EV-2",)
    assert set(summary.overdue_event_ids) == {"EV-1", "EV-2"}
    assert summary.needs_action
    assert summary.completion.completion == Fraction(0)
    factors = {cell.factor: cell for cell in summary.risk_factors}
    assert factors["young_donor"].share_of_events == Fraction(1, 2)
    assert factors["needle_repositioning"].share_of_severe == Fraction(1)
    assert summary.comparison.prior.donations == 1
    assert summary.comparison.ratio is None


def test_summary_monthly_trend_and_empty_period(store: Store) -> None:
    safety = seed_summary_world(store)
    november = datetime(2026, 11, 1, tzinfo=timezone.utc)
    summary = safety.summary(november, JAN_1, now=COLLECTED + timedelta(days=10))
    assert [p.label for p in summary.trend.periods] == ["2026-11", "2026-12"]
    assert summary.trend.periods[0].rate == Fraction(0)
    assert summary.trend.periods[1].rate == Fraction(5000)
    assert summary.trend.slope_per_period == Fraction(5000)
    assert summary.trend.verdict == "rising"
    refused("summary_period_empty",
            lambda: safety.summary(JAN_1, DEC_1, now=COLLECTED))
    empty = safety.summary(datetime(2025, 1, 1, tzinfo=timezone.utc),
                           datetime(2025, 2, 1, tzinfo=timezone.utc),
                           now=COLLECTED)
    assert empty.donations == 0 and empty.overall_rate is None
    assert not empty.needs_action


def test_list_events_filters(store: Store) -> None:
    safety = seed_summary_world(store)
    assert [e.event_id for e in safety.list_events()] == ["EV-1", "EV-2"]
    assert [e.event_id for e in safety.list_events(donor_id="D-1")] == ["EV-2"]
    assert [e.event_id for e in safety.list_events(
        event_type=ds.DonorEventType.VASOVAGAL)] == ["EV-1"]
    assert safety.list_events(site_name="Nowhere") == ()
    refused("donor_safety_event_not_found", lambda: safety.get_event("EV-9"))
