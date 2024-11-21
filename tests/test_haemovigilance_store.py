"""Haemovigilance store: reporting against issued units, listing."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import ACTOR, NOW, refused, seed_unit
from haemovigilance_helpers import ISSUED_AT, make_event, report, seed_issue
from order_helpers import make_hospital
from veinline.haemovigilance import (
    AdverseReactionType,
    EventOutcome,
    Imputability,
    InvestigationStatus,
)
from veinline.haemovigilance_store import HaemovigilanceStore
from veinline.store import Store


def test_report_event_against_issued_unit(store: Store) -> None:
    seed_issue(store, "U-1")
    recorded = report(store)
    assert recorded.status is InvestigationStatus.REPORTED
    assert HaemovigilanceStore(store).get_event("AE-1") == recorded
    trail = store.audit_trail("vigilance", "AE-1")
    assert [(row["action"], row["detail"]) for row in trail] == [
        ("vigilance.report", "unit=U-1 haemolytic severe probable")]


def test_report_refuses_unknown_and_unissued_units(store: Store) -> None:
    seed_issue(store, "U-1")
    seed_unit(store, "U-STOCK", "DON-1", blood_group="A+", status="available")
    refused("unit_not_found", lambda: report(store, unit_id="U-404"))
    refused("unit_not_issued", lambda: report(store, unit_id="U-STOCK"))
    seed_unit(store, "U-ORPHAN", "DON-1", blood_group="A+", status="issued")
    refused("unit_issue_not_recorded", lambda: report(store, unit_id="U-ORPHAN"))


def test_report_refuses_wrong_hospital_and_early_report(store: Store) -> None:
    seed_issue(store, "U-1")
    make_hospital(store, "H-2")
    refused("event_hospital_mismatch", lambda: report(store, hospital_id="H-2"))
    refused("hospital_not_found", lambda: report(store, hospital_id="H-404"))
    early = make_event(reported_at=ISSUED_AT - timedelta(minutes=1))
    refused("reported_before_issue", lambda: report(store, early))


def test_report_refuses_duplicate_and_preconcluded(store: Store) -> None:
    seed_issue(store, "U-1")
    report(store)
    refused("duplicate_adverse_event", lambda: report(store))
    refused("blank_actor", lambda: HaemovigilanceStore(store).report_event(
        make_event("AE-2"), actor=" ", now=NOW))
    investigating = make_event("AE-3", status=InvestigationStatus.UNDER_INVESTIGATION)
    refused("event_must_start_reported", lambda: report(store, investigating))


def test_get_event_unknown_id(store: Store) -> None:
    refused("adverse_event_not_found", lambda: HaemovigilanceStore(store).get_event("AE-404"))


def test_list_events_filters(store: Store) -> None:
    seed_issue(store, "U-1")
    seed_issue(store, "U-2", donation_id="DON-2", hospital_id="H-2", order_id="ORD-2")
    report(store)
    report(store, make_event("AE-2", unit_id="U-2", hospital_id="H-2",
                             reaction_type=AdverseReactionType.FEBRILE,
                             imputability=Imputability.POSSIBLE,
                             reported_at=NOW + timedelta(hours=1)))
    vigilance = HaemovigilanceStore(store)
    assert [event.event_id for event in vigilance.list_events()] == ["AE-1", "AE-2"]
    by_hospital = vigilance.list_events(hospital_id="H-2")
    assert [event.event_id for event in by_hospital] == ["AE-2"]
    assert [event.event_id for event in vigilance.list_events(unit_id="U-1")] == ["AE-1"]
    febrile = vigilance.list_events(reaction_type=AdverseReactionType.FEBRILE)
    assert [event.event_id for event in febrile] == ["AE-2"]
    possible = vigilance.list_events(imputability=Imputability.POSSIBLE)
    assert [event.event_id for event in possible] == ["AE-2"]
    assert vigilance.list_events(status=InvestigationStatus.CONCLUDED) == ()
    assert [event.event_id for event in vigilance.list_events(limit=1, offset=1)] == ["AE-2"]
    refused("bad_page", lambda: vigilance.list_events(limit=0))


@pytest.mark.parametrize(
    "status", ["quarantined", "reserved", "discarded", "expired", "return_quarantine"])
def test_report_refuses_each_unissued_status(store: Store, status: str) -> None:
    seed_issue(store, "U-1", status=status)
    refused("unit_not_issued", lambda: report(store))


def test_investigate_then_conclude_revises_assessment(store: Store) -> None:
    seed_issue(store, "U-1")
    report(store)
    vigilance = HaemovigilanceStore(store)
    investigating = vigilance.investigate_event("AE-1", actor=ACTOR, notes="samples requested")
    assert investigating.status is InvestigationStatus.UNDER_INVESTIGATION
    concluded = vigilance.conclude_event(
        "AE-1", findings="DAT positive, clerical error excluded", actor=ACTOR,
        imputability=Imputability.DEFINITE, outcome=EventOutcome.RECOVERED,
        at=NOW + timedelta(days=2))
    assert concluded.is_concluded and concluded.concluded_at == NOW + timedelta(days=2)
    assert concluded.imputability is Imputability.DEFINITE
    assert concluded.outcome is EventOutcome.RECOVERED
    assert concluded.findings == "samples requested; DAT positive, clerical error excluded"
    actions = [row["action"] for row in store.audit_trail("vigilance", "AE-1")]
    assert actions == ["vigilance.report", "vigilance.investigate", "vigilance.conclude"]


def test_investigation_guards(store: Store) -> None:
    seed_issue(store, "U-1")
    report(store)
    vigilance = HaemovigilanceStore(store)
    refused("invalid_adverse_event_transition", lambda: vigilance.conclude_event(
        "AE-1", findings="too soon", actor=ACTOR, at=NOW))
    refused("adverse_event_not_found", lambda: vigilance.investigate_event("AE-404", actor=ACTOR))
    refused("blank_actor", lambda: vigilance.investigate_event("AE-1", actor=""))
    vigilance.investigate_event("AE-1", actor=ACTOR)
    refused("invalid_adverse_event_transition",
            lambda: vigilance.investigate_event("AE-1", actor=ACTOR))
    refused("blank_findings", lambda: vigilance.conclude_event(
        "AE-1", findings="  ", actor=ACTOR, at=NOW))
    refused("concluded_before_reported", lambda: vigilance.conclude_event(
        "AE-1", findings="backdated", actor=ACTOR, at=NOW - timedelta(hours=1)))
    vigilance.conclude_event("AE-1", findings="done", actor=ACTOR, at=NOW)
    refused("invalid_adverse_event_transition", lambda: vigilance.conclude_event(
        "AE-1", findings="again", actor=ACTOR, at=NOW))


def test_conclude_keeps_reported_assessment_when_omitted(store: Store) -> None:
    seed_issue(store, "U-1")
    report(store)
    vigilance = HaemovigilanceStore(store)
    vigilance.investigate_event("AE-1", actor=ACTOR)
    concluded = vigilance.conclude_event("AE-1", findings="no new evidence",
                                         actor=ACTOR, at=NOW)
    assert concluded.imputability is Imputability.PROBABLE
    assert concluded.findings == "no new evidence"
