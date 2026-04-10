"""Capacity store: audited plans/scenarios, derived assessments."""

from __future__ import annotations

from fractions import Fraction

from capacity_helpers import AT, make_inputs, make_plan, make_scenario
from conftest import ACTOR, refused
from veinline.capacity_store import CapacityStore
from veinline.store import Store


def record(store: Store, plan_id: str = "CAP-1", **changes: object) -> CapacityStore:
    capacity = CapacityStore(store)
    capacity.record_plan(plan_id, "Central Donor Centre", make_inputs(**changes),
                         at=AT, actor=ACTOR)
    return capacity


def test_record_plan_round_trips_exact_inputs(store: Store) -> None:
    capacity = CapacityStore(store)
    result = capacity.record_plan("CAP-1", "Central Donor Centre", make_inputs(),
                                  at=AT, notes=" spring ", actor=ACTOR)
    assert result.assessment.effective_capacity == 1920
    assert result.assessment.demand_gap == 80
    stored = capacity.get_plan("CAP-1")
    assert stored == make_plan(notes="spring", actor=ACTOR)
    assert stored.inputs.yield_fraction == Fraction(9, 10)
    assert capacity.assess_plan("CAP-1").assessment.coverage == Fraction(24, 25)
    audit = store.query("SELECT action, entity_type, entity_id, actor FROM audit_log")
    assert [(row["action"], row["entity_type"], row["entity_id"], row["actor"])
            for row in audit] == [("capacity.plan", "capacity", "CAP-1", ACTOR)]


def test_duplicate_and_missing_plan_refused(store: Store) -> None:
    capacity = record(store)
    refused("duplicate_plan", lambda: capacity.record_plan(
        "CAP-1", "Other", make_inputs(), at=AT, actor=ACTOR))
    refused("plan_not_found", lambda: capacity.get_plan("CAP-404"))
    refused("blank_actor", lambda: capacity.record_plan(
        "CAP-2", "Other", make_inputs(), at=AT, actor=" "))


def test_invalid_plan_stores_nothing(store: Store) -> None:
    capacity = CapacityStore(store)
    refused("no_stations", lambda: capacity.record_plan(
        "CAP-1", "Central", make_inputs(chairs=0, beds=0), at=AT, actor=ACTOR))
    assert capacity.list_plans() == ()
    assert store.scalar("SELECT COUNT(*) FROM audit_log") == 0


def test_record_scenario_judged_and_audited(store: Store) -> None:
    capacity = record(store)
    recorded = capacity.record_scenario(make_scenario(extra_sessions=1),
                                        at=AT, actor=ACTOR)
    assert recorded.result.capacity_gain == 96
    assert recorded.result.usable_gain == Fraction(432, 5)
    assert recorded.result.closes_gap
    listed = capacity.list_scenarios("CAP-1")
    assert [item.scenario.scenario_id for item in listed] == ["SCN-1"]
    assert listed[0].result.variant.effective_capacity == 2016
    actions = [row["action"] for row in
               store.query("SELECT action FROM audit_log ORDER BY audit_id")]
    assert actions == ["capacity.plan", "capacity.scenario"]


def test_scenario_refusals_store_nothing(store: Store) -> None:
    capacity = record(store, session_minutes=960)
    refused("empty_scenario", lambda: capacity.record_scenario(
        make_scenario(), at=AT, actor=ACTOR))
    refused("plan_not_found", lambda: capacity.record_scenario(
        make_scenario(plan_id="CAP-404", extra_sessions=1), at=AT, actor=ACTOR))
    refused("session_minutes_out_of_range", lambda: capacity.record_scenario(
        make_scenario(extended_minutes=1), at=AT, actor=ACTOR))
    assert capacity.list_scenarios("CAP-1") == ()
    capacity.record_scenario(make_scenario(extra_sessions=1), at=AT, actor=ACTOR)
    refused("duplicate_scenario", lambda: capacity.record_scenario(
        make_scenario(extra_sessions=2), at=AT, actor=ACTOR))


def test_summary_aggregates_shortfalls(store: Store) -> None:
    capacity = record(store)
    capacity.record_plan("CAP-2", "North Centre",
                         make_inputs(demand_donations=1800), at=AT, actor=ACTOR)
    capacity.record_plan("CAP-3", "Central Donor Centre",
                         make_inputs(nurses=2), at=AT, actor=ACTOR)
    summary = capacity.summary()
    assert [item.plan.plan_id for item in summary.plans] == ["CAP-1", "CAP-2", "CAP-3"]
    assert summary.total_demand == 2000 + 1800 + 2000
    assert summary.total_effective == 1920 + 1920 + 960
    assert summary.total_shortfall == 80 + 1040
    assert summary.shortfall_plans == 2 and summary.shortfall
    assert summary.expected_usable == Fraction(1728 + 1728 + 864)
    assert summary.worst_coverage_plan == "CAP-3"
    central = capacity.summary(centre_name="Central Donor Centre")
    assert [item.plan.plan_id for item in central.plans] == ["CAP-1", "CAP-3"]
    page = capacity.summary(limit=1, offset=1)
    assert [item.plan.plan_id for item in page.plans] == ["CAP-2"]
    assert not page.shortfall


def test_empty_summary(store: Store) -> None:
    summary = CapacityStore(store).summary()
    assert summary.plans == ()
    assert summary.total_demand == summary.total_effective == 0
    assert summary.expected_usable == Fraction(0)
    assert summary.worst_coverage_plan is None
    assert not summary.shortfall
    refused("bad_page", lambda: CapacityStore(store).summary(limit=0))
