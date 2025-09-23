"""Exchange store: audited plans/sessions, machine and patient guards."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

import pytest

from conftest import ACTOR, refused
from test_exchange_domain import make_plan, make_session
from veinline.apheresis import ApheresisMachine, MachineStatus
from veinline.apheresis_store import ApheresisStore
from veinline.exchange_store import ExchangeStore
from veinline.store import Store


def seed_machine(store: Store, status: MachineStatus = MachineStatus.ACTIVE) -> None:
    machines = ApheresisStore(store)
    machines.register_machine(
        ApheresisMachine("APH-1", "North Hall", ("red_cell_exchange",)), actor=ACTOR)
    if status is not MachineStatus.ACTIVE:
        machines.transition_machine("APH-1", status, actor=ACTOR)


@pytest.fixture()
def exchange(store: Store) -> ExchangeStore:
    return ExchangeStore(store)


@pytest.fixture()
def planned(exchange: ExchangeStore, store: Store) -> ExchangeStore:
    seed_machine(store)
    exchange.add_plan(make_plan(), actor=ACTOR)
    return exchange


def test_plan_round_trip_and_audit(store: Store, exchange: ExchangeStore) -> None:
    stored = exchange.add_plan(make_plan(), actor=ACTOR)
    assert exchange.get_plan("RCE-1") == stored
    assert stored.fraction_remaining == Fraction(36, 85)
    assert [plan.plan_id for plan in exchange.list_plans(patient_ref="SCD-1")] == ["RCE-1"]
    rows = store.query("SELECT action, entity_type, actor FROM audit_log"
                       " WHERE entity_id = 'RCE-1'")
    assert [(row["action"], row["entity_type"], row["actor"]) for row in rows] == [
        ("exchange_plan.add", "exchange_plan", ACTOR)]
    refused("duplicate_exchange_plan", lambda: exchange.add_plan(make_plan(), actor=ACTOR))
    refused("blank_actor", lambda: exchange.add_plan(make_plan(plan_id="RCE-2"), actor=" "))


def test_session_recorded_assessed_and_summarised(store: Store,
                                                  planned: ExchangeStore) -> None:
    exchange = planned
    session, assessment = exchange.record_session(make_session(), actor=ACTOR)
    assert assessment.target_met and session.recorded_by == ACTOR
    summary = exchange.summary("SCD-1")
    assert summary.units_used == 6 and summary.latest_target_met is True
    assert exchange.list_sessions(plan_id="RCE-1")[0].session_id == "EXS-1"
    rows = store.query("SELECT detail FROM audit_log WHERE entity_id = 'EXS-1'")
    assert "target met" in str(rows[0]["detail"])


def test_missed_target_is_recorded_not_refused(planned: ExchangeStore) -> None:
    exchange = planned
    _, assessment = exchange.record_session(
        make_session(post_hbs=Fraction(2, 5)), actor=ACTOR)
    assert not assessment.target_met
    assert exchange.summary("SCD-1").reason_codes == ("post_hbs_above_target",)


def test_session_guards(store: Store, exchange: ExchangeStore) -> None:
    exchange.add_plan(make_plan(), actor=ACTOR)
    refused("machine_not_found", lambda: exchange.record_session(make_session(), actor=ACTOR))
    seed_machine(store, MachineStatus.MAINTENANCE)
    refused("machine_not_active", lambda: exchange.record_session(make_session(), actor=ACTOR))
    refused("session_patient_mismatch",
            lambda: exchange.record_session(make_session(patient_ref="SCD-2"), actor=ACTOR))
    early = replace(make_session(), performed_at=datetime(2026, 12, 24, tzinfo=timezone.utc))
    refused("session_before_plan", lambda: exchange.record_session(early, actor=ACTOR))
    refused("exchange_patient_not_found", lambda: exchange.summary("SCD-9"))
    assert date(2026, 12, 28) == exchange.get_plan("RCE-1").planned_on
