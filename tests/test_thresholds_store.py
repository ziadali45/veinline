"""Threshold store: actor/audit, exact round-trip, summary aggregation."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from fractions import Fraction

from conftest import ACTOR, refused
from test_thresholds_domain import NOW, decision
from veinline import thresholds as th
from veinline.blood import ComponentType
from veinline.store import Store
from veinline.thresholds_store import ThresholdStore


def test_record_round_trip_actor_and_audit(store: Store) -> None:
    assert store.schema_version >= 63
    thresholds = ThresholdStore(store)
    judged = thresholds.record_decision(decision(recorded_by="ignored"), actor=ACTOR)
    assert judged.decision.recorded_by == ACTOR
    assert judged.assessment.classification is th.Appropriateness.APPROPRIATE
    fetched = thresholds.get_decision(" TH-1 ")
    assert fetched.decision == judged.decision
    rows = store.query("SELECT actor, action, entity_type, entity_id, detail "
                       "FROM audit_log WHERE entity_id = 'TH-1'")
    assert len(rows) == 1
    assert tuple(rows[0])[:4] == (ACTOR, "threshold_decision.record",
                                  "threshold_decision", "TH-1")
    assert "hb_g_l 65 g/L" in str(rows[0][4]) and "appropriate" in str(rows[0][4])
    refused("duplicate_threshold_decision",
            lambda: thresholds.record_decision(decision(), actor=ACTOR))
    refused("blank_actor", lambda: thresholds.record_decision(
        decision(decision_id="TH-2"), actor="  "))
    refused("threshold_decision_not_found", lambda: thresholds.get_decision("TH-9"))


def test_exact_fraction_measurements_round_trip(store: Store) -> None:
    thresholds = ThresholdStore(store)
    plasma = decision(component_type=ComponentType.PLASMA,
                      context=th.ThresholdContext.PLASMA_ACTIVE_BLEEDING, hb_g_l=None,
                      inr=Fraction(8, 5), weight_grams=70_000, units_given=4)
    thresholds.record_decision(plasma, actor=ACTOR)
    fetched = thresholds.get_decision("TH-1").decision
    assert fetched.inr == Fraction(8, 5) and fetched.hb_g_l is None
    cryo = replace(plasma, decision_id="TH-2", component_type=ComponentType.CRYOPRECIPITATE,
                   context=th.ThresholdContext.OBSTETRIC_BLEEDING, inr=None,
                   fibrinogen_g_l=Fraction(19, 10), weight_grams=None, units_given=1)
    thresholds.record_decision(cryo, actor=ACTOR)
    assert thresholds.get_decision("TH-2").decision.fibrinogen_g_l == Fraction(19, 10)


def test_summary_counts_rates_filters_and_page(store: Store) -> None:
    thresholds = ThresholdStore(store)
    cases = [
        decision(decision_id="TH-1", hb_g_l=65),  # appropriate
        decision(decision_id="TH-2", hb_g_l=95, decided_at=NOW + timedelta(hours=1)),
        decision(decision_id="TH-3", hb_g_l=85, decided_at=NOW + timedelta(hours=2),
                 override_reason=th.OverrideReason.SYMPTOMATIC,
                 override_justification="breathless at rest, documented"),
        decision(decision_id="TH-4", hb_g_l=70, patient_ref="PAT-2",
                 decided_at=NOW + timedelta(hours=3)),  # borderline
        decision(decision_id="TH-5", hb_g_l=60, units_given=2,
                 decided_at=NOW + timedelta(hours=4)),  # single-unit breach
    ]
    for case in cases:
        thresholds.record_decision(case, actor=ACTOR)
    summary = thresholds.summary()
    assert (summary.total, summary.appropriate, summary.appropriate_with_override,
            summary.borderline, summary.inappropriate) == (5, 1, 1, 1, 2)
    assert summary.overrides == 1 and summary.inappropriate_rate == Fraction(2, 5)
    assert (summary.multi_unit_decisions, summary.single_unit_breaches) == (1, 1)
    assert summary.single_unit_compliance_rate == 0
    assert [item.decision.decision_id for item in summary.decisions] == [
        "TH-5", "TH-4", "TH-3", "TH-2", "TH-1"]  # newest first
    assert [(item.component_type, item.total, item.inappropriate, item.overrides)
            for item in summary.by_component] == [(ComponentType.RED_CELLS, 5, 2, 1)]
    patient = thresholds.summary(patient_ref="PAT-2")
    assert patient.total == 1 and patient.borderline == 1
    flagged = thresholds.summary(classification=th.Appropriateness.INAPPROPRIATE, limit=1)
    assert flagged.total == 2 and len(flagged.decisions) == 1
    assert flagged.decisions[0].decision.decision_id == "TH-5"
    empty = thresholds.summary(patient_ref="PAT-9")
    assert empty.total == 0 and empty.inappropriate_rate is None
    assert empty.single_unit_compliance_rate is None and empty.by_component == ()
    refused("bad_page", lambda: thresholds.summary(limit=0))
