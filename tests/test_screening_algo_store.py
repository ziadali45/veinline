"""Screening-algorithm store: evaluations recorded, linked, audited."""

from __future__ import annotations

from conftest import ACTOR, NOW, refused, seed_donation
from veinline import screening_algo as algo
from veinline.screening_algo import Marker, MarkerResult, Outcome
from veinline.screening_algo_store import ScreeningAlgoStore
from veinline.store import Store

NR, R = Outcome.NONREACTIVE, Outcome.REACTIVE


def _panel(**overrides: MarkerResult) -> tuple[MarkerResult, ...]:
    return tuple(overrides.get(marker.value, MarkerResult(marker, NR))
                 for marker in algo.PANEL)


def test_evaluate_records_panel_and_audit(store: Store) -> None:
    seed_donation(store)
    areas = ScreeningAlgoStore(store)
    recorded = areas.evaluate("EV-1", "DON-1", _panel(), evaluated_at=NOW,
                              actor=ACTOR)
    assert recorded.panel.decision is algo.ReleaseDecision.RELEASE
    assert recorded.record.actor == ACTOR
    fetched = areas.get_evaluation("EV-1")
    assert fetched.results == _panel()
    assert fetched.record.decision is algo.ReleaseDecision.RELEASE
    audit = store.query("SELECT action, entity_id, detail FROM audit_log"
                        " WHERE action = 'screening_algo.evaluated'")
    assert [(row["entity_id"], "decision release" in row["detail"])
            for row in audit] == [("EV-1", True)]
    assert store.schema_version >= 38


def test_repeat_reactive_evaluation_discards_and_roundtrips(store: Store) -> None:
    seed_donation(store)
    areas = ScreeningAlgoStore(store)
    reactive = MarkerResult(Marker.HBSAG, R, (R, NR),
                            algo.ConfirmatoryOutcome.NEGATIVE)
    recorded = areas.evaluate("EV-2", "DON-1", _panel(hbsag=reactive),
                              evaluated_at=NOW, notes="  confirmatory back  ",
                              actor=ACTOR)
    assert recorded.panel.decision is algo.ReleaseDecision.DISCARD
    fetched = areas.get_evaluation("EV-2")
    assert fetched.results[0] == reactive
    assert fetched.record.notes == "confirmatory back"
    rows = areas.list_evaluations(donation_id="DON-1",
                                  decision=algo.ReleaseDecision.DISCARD)
    assert [row.evaluation_id for row in rows] == ["EV-2"]
    assert areas.list_evaluations(decision=algo.ReleaseDecision.RELEASE) == ()


def test_evaluate_refusals(store: Store) -> None:
    seed_donation(store)
    areas = ScreeningAlgoStore(store)
    areas.evaluate("EV-1", "DON-1", _panel(), evaluated_at=NOW, actor=ACTOR)
    refused("duplicate_screening_evaluation", lambda: areas.evaluate(
        "EV-1", "DON-1", _panel(), evaluated_at=NOW, actor=ACTOR))
    refused("donation_not_found", lambda: areas.evaluate(
        "EV-9", "DON-404", _panel(), evaluated_at=NOW, actor=ACTOR))
    refused("screening_evaluation_not_found",
            lambda: areas.get_evaluation("EV-404"))
    refused("invalid_screening_sequence", lambda: areas.evaluate(
        "EV-3", "DON-1", (MarkerResult(Marker.HBSAG, NR, (NR,)),),
        evaluated_at=NOW, actor=ACTOR))
