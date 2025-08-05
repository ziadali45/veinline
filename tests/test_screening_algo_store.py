"""Screening-algorithm store: evaluations recorded, linked, audited."""

from __future__ import annotations

from fractions import Fraction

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


def _seed_pool_donations(store: Store) -> tuple[str, ...]:
    members = ("DON-1", "DON-2", "DON-3")
    for member in members:
        seed_donation(store, member)
    return members


def test_record_pool_resolution_and_roundtrip(store: Store) -> None:
    members = _seed_pool_donations(store)
    areas = ScreeningAlgoStore(store)
    recorded = areas.record_pool(
        "POOL-1", Marker.NAT_HIV, members, R, {"DON-2": R, "DON-3": NR},
        recorded_at=NOW, actor=ACTOR)
    assert recorded.resolution.donations(algo.Disposition.DISCARD) == ("DON-2",)
    assert recorded.resolution.donations(algo.Disposition.HELD) == ("DON-1",)
    assert [step.kind for step in recorded.steps] == [
        "pool", "individual_discriminatory_nat"]
    fetched = areas.get_pool("POOL-1")
    assert fetched.resolution == recorded.resolution
    audit = store.query("SELECT detail FROM audit_log"
                        " WHERE action = 'screening_algo.pool_recorded'")
    assert "discard DON-2" in str(audit[0]["detail"])


def test_record_pool_refusals(store: Store) -> None:
    members = _seed_pool_donations(store)
    areas = ScreeningAlgoStore(store)
    areas.record_pool("POOL-1", Marker.NAT_HCV, members, NR,
                      recorded_at=NOW, actor=ACTOR)
    refused("duplicate_screening_pool", lambda: areas.record_pool(
        "POOL-1", Marker.NAT_HCV, members, NR, recorded_at=NOW, actor=ACTOR))
    refused("donation_not_found", lambda: areas.record_pool(
        "POOL-2", Marker.NAT_HCV, ("DON-1", "DON-404"), NR,
        recorded_at=NOW, actor=ACTOR))
    refused("pool_marker_not_nat", lambda: areas.record_pool(
        "POOL-3", Marker.HBSAG, members, NR, recorded_at=NOW, actor=ACTOR))
    refused("screening_pool_not_found", lambda: areas.get_pool("POOL-404"))


def test_summary_yield_and_pool_counts(store: Store) -> None:
    members = _seed_pool_donations(store)
    areas = ScreeningAlgoStore(store)
    areas.evaluate("EV-1", "DON-1", _panel(), evaluated_at=NOW, actor=ACTOR)
    positive = MarkerResult(Marker.HBSAG, R, (R, NR),
                            algo.ConfirmatoryOutcome.POSITIVE)
    areas.evaluate("EV-2", "DON-2", _panel(hbsag=positive),
                   evaluated_at=NOW, actor=ACTOR)
    areas.record_pool("POOL-1", Marker.NAT_HBV, members, R, {"DON-2": R},
                      recorded_at=NOW, actor=ACTOR)
    summary = areas.summary()
    assert summary.evaluations == 2
    assert summary.decisions == {"release": 1, "discard": 1}
    hbsag = summary.markers[0]
    assert hbsag.marker is Marker.HBSAG
    assert hbsag.analysis.counts == algo.YieldCounts(2, 1, 1, 1, 0)
    assert hbsag.analysis.confirmed_yield == Fraction(1, 2)
    assert summary.overall.counts.tested == 16
    assert summary.overall.confirmed_yield == Fraction(1, 16)
    assert summary.pools == 1 and summary.pool_outcomes == {"reactive": 1}
    assert summary.pool_members == {"held": 2, "discard": 1}
