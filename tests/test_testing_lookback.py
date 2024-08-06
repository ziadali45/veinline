"""Lookback creation window, dedupe, worklist order, and resolution."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import ACTOR, refused, seed_donation, seed_unit
from testing_helpers import (
    COLLECTED,
    HCV,
    HIV,
    TESTED,
    audit_actions,
    confirm_positive,
    donation_status,
    record,
    unit_state,
)
from veinline.lookback_store import LookbackStore
from veinline.store import Store
from veinline.testing_reports import testing_summary as summary_report


def _seed_prior(store: Store, donation_id: str, days_before: int, status: str) -> None:
    seed_donation(
        store, donation_id, status=status, collected_at=COLLECTED - timedelta(days=days_before)
    )


@pytest.fixture()
def trigger(store: Store) -> Store:
    seed_donation(store, "DON-TRIGGER", collected_at=COLLECTED)
    return store


def test_lookback_cases_created_for_window_priors_only(trigger: Store) -> None:
    _seed_prior(trigger, "P-OLD", 366, "released")
    _seed_prior(trigger, "P-EDGE", 365, "released")
    _seed_prior(trigger, "P-RECENT", 30, "quarantined")
    _seed_prior(trigger, "P-DISCARDED", 20, "discarded")
    seed_donation(trigger, "P-FUTURE", collected_at=COLLECTED + timedelta(days=5))
    outcome = confirm_positive(trigger, "DON-TRIGGER", HIV)
    assert len(outcome.lookback_case_ids) == 2
    cases = LookbackStore(trigger).list_cases(status="open")
    assert [c.prior_donation_id for c in cases] == ["P-EDGE", "P-RECENT"]
    assert [c.priority for c in cases] == ["high", "standard"]
    assert all(c.trigger_donation_id == "DON-TRIGGER" for c in cases)
    assert all(c.test_code is HIV for c in cases)
    assert all(c.created_at == TESTED + timedelta(hours=3) for c in cases)
    assert audit_actions(trigger, "lookback_case", cases[0].case_id) == ["lookback.created"]
    summary = summary_report(trigger)
    assert summary.open_lookbacks == 2
    assert [(lb.status, lb.test_code, lb.count) for lb in summary.lookbacks] == [("open", HIV, 2)]


def test_lookback_stops_at_last_confirmed_negative(trigger: Store) -> None:
    _seed_prior(trigger, "P-BEFORE", 120, "released")
    _seed_prior(trigger, "P-NEGATIVE", 90, "quarantined")
    _seed_prior(trigger, "P-AFTER", 30, "released")
    record(
        trigger,
        "P-NEGATIVE",
        HIV,
        "initial",
        "negative",
        at=COLLECTED - timedelta(days=90) + timedelta(hours=6),
    )
    # Recording quarantined it; restore released as the donations area
    # would have left a released prior donation.
    trigger.execute("UPDATE donations SET status = 'released' WHERE donation_id = 'P-NEGATIVE'")
    outcome = confirm_positive(trigger, "DON-TRIGGER", HIV)
    assert len(outcome.lookback_case_ids) == 1
    cases = LookbackStore(trigger).list_cases()
    assert [c.prior_donation_id for c in cases] == ["P-AFTER"]


def test_lookback_dedupe_open_case_per_prior_and_test(trigger: Store) -> None:
    _seed_prior(trigger, "P-1", 30, "released")
    first = confirm_positive(trigger, "DON-TRIGGER", HIV)
    assert len(first.lookback_case_ids) == 1
    seed_donation(trigger, "DON-TRIGGER-2", collected_at=COLLECTED + timedelta(days=10))
    second = confirm_positive(trigger, "DON-TRIGGER-2", HIV, at=TESTED + timedelta(days=10))
    assert second.lookback_case_ids == ()  # open case already covers P-1 for HIV
    seed_donation(trigger, "DON-TRIGGER-3", collected_at=COLLECTED + timedelta(days=20))
    third = confirm_positive(trigger, "DON-TRIGGER-3", HCV, at=TESTED + timedelta(days=20))
    assert len(third.lookback_case_ids) == 1  # different marker, new case
    cases = LookbackStore(trigger).list_cases(donor_id="D-1")
    assert {(c.prior_donation_id, c.test_code) for c in cases} == {("P-1", HIV), ("P-1", HCV)}


def test_cleared_case_does_not_suppress_new_trigger(trigger: Store) -> None:
    _seed_prior(trigger, "P-1", 30, "released")
    confirm_positive(trigger, "DON-TRIGGER", HIV)
    case = LookbackStore(trigger).list_cases()[0]
    LookbackStore(trigger).resolve_case(
        case.case_id, outcome="cleared", actor=ACTOR, notes="retest negative", resolved_at=TESTED
    )
    seed_donation(trigger, "DON-TRIGGER-2", collected_at=COLLECTED + timedelta(days=10))
    outcome = confirm_positive(trigger, "DON-TRIGGER-2", HIV, at=TESTED + timedelta(days=10))
    assert len(outcome.lookback_case_ids) == 1
    assert len(LookbackStore(trigger).list_cases(status="open")) == 1
    assert len(LookbackStore(trigger).list_cases(status="cleared")) == 1


def _open_case(store: Store) -> str:
    _seed_prior(store, "P-1", 30, "released")
    confirm_positive(store, "DON-TRIGGER", HIV)
    return LookbackStore(store).list_cases()[0].case_id


def test_resolve_cleared_then_closed_keeps_notes_and_time(trigger: Store) -> None:
    case_id = _open_case(trigger)
    lookbacks = LookbackStore(trigger)
    cleared = lookbacks.resolve_case(
        case_id, outcome="cleared", actor=ACTOR, notes="archive sample negative", resolved_at=TESTED
    )
    assert cleared.case.status == "cleared"
    assert cleared.units_discarded == ()
    assert cleared.case.resolved_at == TESTED
    closed = lookbacks.resolve_case(
        case_id,
        outcome="closed",
        actor=ACTOR,
        notes="recipient tracing complete",
        resolved_at=TESTED + timedelta(days=2),
    )
    assert closed.case.status == "closed"
    assert closed.case.resolved_at == TESTED  # original resolution time stands
    assert closed.case.resolution_notes == ("archive sample negative; recipient tracing complete")
    assert audit_actions(trigger, "lookback_case", case_id) == [
        "lookback.created",
        "lookback.cleared",
        "lookback.closed",
    ]


def test_resolve_confirmed_discards_prior_units_and_donation(trigger: Store) -> None:
    case_id = _open_case(trigger)
    seed_unit(trigger, "U-1", "P-1", status="available")
    seed_unit(trigger, "U-2", "P-1", status="quarantined")
    seed_unit(trigger, "U-3", "P-1", status="expired")
    resolution = LookbackStore(trigger).resolve_case(
        case_id,
        outcome="confirmed",
        actor=ACTOR,
        notes="archive sample reactive",
        resolved_at=TESTED,
    )
    assert resolution.units_discarded == ("U-1", "U-2")
    assert unit_state(trigger, "U-1") == ("discarded", "lookback_confirmed")
    assert unit_state(trigger, "U-2") == ("discarded", "lookback_confirmed")
    assert unit_state(trigger, "U-3")[0] == "expired"
    assert donation_status(trigger, "P-1") == "discarded"
    assert "donation.discarded" in audit_actions(trigger, "donation", "P-1")


def test_resolve_guards(trigger: Store) -> None:
    case_id = _open_case(trigger)
    lookbacks = LookbackStore(trigger)
    refused(
        "invalid_lookback_transition",
        lambda: lookbacks.resolve_case(
            case_id, outcome="closed", actor=ACTOR, notes="skip outcome"
        ),
    )
    refused(
        "unknown_lookback_outcome",
        lambda: lookbacks.resolve_case(case_id, outcome="ignored", actor=ACTOR, notes="no"),
    )
    refused(
        "blank_resolution_notes",
        lambda: lookbacks.resolve_case(case_id, outcome="cleared", actor=ACTOR, notes="  "),
    )
    refused(
        "blank_actor",
        lambda: lookbacks.resolve_case(case_id, outcome="cleared", actor="", notes="x"),
    )
    refused(
        "lookback_not_found",
        lambda: lookbacks.resolve_case("LB-X", outcome="cleared", actor=ACTOR, notes="x"),
    )
    lookbacks.resolve_case(case_id, outcome="cleared", actor=ACTOR, notes="negative")
    refused(
        "invalid_lookback_transition",
        lambda: lookbacks.resolve_case(
            case_id, outcome="confirmed", actor=ACTOR, notes="changed mind"
        ),
    )
    lookbacks.resolve_case(case_id, outcome="closed", actor=ACTOR, notes="done")
    refused(
        "invalid_lookback_transition",
        lambda: lookbacks.resolve_case(case_id, outcome="closed", actor=ACTOR, notes="again"),
    )


def test_list_filters_pagination_and_validation(trigger: Store) -> None:
    _seed_prior(trigger, "P-1", 60, "quarantined")
    _seed_prior(trigger, "P-2", 30, "released")
    _seed_prior(trigger, "P-3", 10, "released")
    confirm_positive(trigger, "DON-TRIGGER", HIV)
    lookbacks = LookbackStore(trigger)
    # Released priors first (oldest first), then standard priority.
    assert [c.prior_donation_id for c in lookbacks.list_cases()] == ["P-2", "P-3", "P-1"]
    page = lookbacks.list_cases(limit=1, offset=1)
    assert [c.prior_donation_id for c in page] == ["P-3"]
    assert lookbacks.list_cases(donor_id="D-OTHER") == ()
    refused("unknown_lookback_status", lambda: lookbacks.list_cases(status="pending"))
    refused("bad_page", lambda: lookbacks.list_cases(limit=0))
    refused("lookback_not_found", lambda: lookbacks.get_case("LB-X"))
    case = lookbacks.list_cases()[0]
    assert lookbacks.get_case(case.case_id).prior_collected_at == COLLECTED - timedelta(days=30)
