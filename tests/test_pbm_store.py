"""PBM persistence: actor, audit, summary, non-compliant listing."""

from datetime import date
from fractions import Fraction

import pytest

from conftest import ACTOR, TODAY, refused
from pbm_helpers import make_episode, make_plan, make_salvage, make_screening
from veinline import pbm
from veinline.pbm_store import PbmStore
from veinline.store import Store


@pytest.fixture()
def pbm_store(store: Store) -> PbmStore:
    return PbmStore(store)


def seed_bundle(pbm_store: PbmStore) -> None:
    pbm_store.record_screening(make_screening(), actor=ACTOR, today=TODAY)
    pbm_store.record_plan(make_plan(), actor=ACTOR, today=TODAY)
    pbm_store.record_salvage(make_salvage(), actor=ACTOR, today=TODAY)
    pbm_store.record_episode(make_episode(), actor=ACTOR, today=TODAY)


def test_records_round_trip_exactly(pbm_store: PbmStore) -> None:
    seed_bundle(pbm_store)
    screening = pbm_store.get_screening("SCR-1")
    assert screening.haemoglobin_g_dl == Fraction(23, 2)
    assert screening.ferritin_ng_ml == 20 and screening.weight_grams == 70_000
    assert screening.recorded_by == ACTOR
    plan = pbm_store.plans_for("SCR-1")[0]
    assert plan.iron_action is pbm.IronAction.ORAL and plan.salvage_planned is True
    assert plan.txa_contraindications == ()
    assert pbm_store.salvage_for("SCR-1")[0].returned_ml == 300
    episode = pbm_store.episodes_for("SCR-1")[0]
    assert episode.pre_transfusion_hb_g_dl == Fraction(69, 10)
    assert episode.post_transfusion_hb_g_dl == Fraction(15, 2)
    assert episode.reassessed_between_units is False


def test_duplicates_missing_and_blank_actor(pbm_store: PbmStore) -> None:
    pbm_store.record_screening(make_screening(), actor=ACTOR, today=TODAY)
    refused("duplicate_pbm_screening", lambda: pbm_store.record_screening(
        make_screening(), actor=ACTOR, today=TODAY))
    refused("pbm_screening_not_found", lambda: pbm_store.record_plan(
        make_plan(screening_id="SCR-404"), actor=ACTOR, today=TODAY))
    refused("blank_actor", lambda: pbm_store.record_salvage(
        make_salvage(), actor=" ", today=TODAY))
    refused("pbm_patient_not_found", lambda: pbm_store.summary("PAT-404"))
    refused("pbm_screening_not_found", lambda: pbm_store.compliance("SCR-404"))


def test_summary_and_compliance(pbm_store: PbmStore) -> None:
    seed_bundle(pbm_store)
    summary = pbm_store.summary("PAT-1")
    assert summary.anaemic and summary.compliant
    assert summary.bundle.score == 1 and len(summary.screenings) == 1
    assert summary.plan is not None and summary.plan.plan_id == "PLAN-1"
    assert pbm_store.compliance("SCR-1").score == 1
    assert pbm_store.non_compliant() == ()
    # A later screening supersedes the picture: no plan yet, so the
    # patient joins the non-compliant list at score 1/4.
    pbm_store.record_screening(make_screening(
        screening_id="SCR-2", screened_on=date(2026, 12, 1),
        surgery_on=date(2027, 1, 20)), actor=ACTOR, today=TODAY)
    summary = pbm_store.summary("PAT-1")
    assert summary.latest.screening_id == "SCR-2" and summary.plan is None
    assert summary.bundle.score == Fraction(1, 4)
    flagged = pbm_store.non_compliant()
    assert [item.patient_ref for item in flagged] == ["PAT-1"]


def test_non_compliant_sorted_worst_first(pbm_store: PbmStore) -> None:
    # PAT-2: minor procedure, well, only screening applies -> compliant.
    pbm_store.record_screening(make_screening(
        screening_id="SCR-2", patient_ref="PAT-2",
        procedure=pbm.ProcedureCategory.MINOR, haemoglobin_g_dl=Fraction(14),
        ferritin_ng_ml=Fraction(80)), actor=ACTOR, today=TODAY)
    # PAT-3: plan recorded but no salvage -> 3 of 4 applicable.
    pbm_store.record_screening(make_screening(
        screening_id="SCR-3", patient_ref="PAT-3"), actor=ACTOR, today=TODAY)
    pbm_store.record_plan(make_plan(plan_id="PLAN-3", screening_id="SCR-3"),
                          actor=ACTOR, today=TODAY)
    # PAT-1: nothing after screening -> 1 of 4, listed first.
    pbm_store.record_screening(make_screening(), actor=ACTOR, today=TODAY)
    flagged = pbm_store.non_compliant()
    assert [(item.patient_ref, item.bundle.score) for item in flagged] == [
        ("PAT-1", Fraction(1, 4)), ("PAT-3", Fraction(3, 4))]
    assert [item.patient_ref for item in pbm_store.non_compliant(limit=1, offset=1)] == ["PAT-3"]
    refused("bad_page", lambda: pbm_store.non_compliant(limit=0))


def test_writes_are_audited(pbm_store: PbmStore, store: Store) -> None:
    seed_bundle(pbm_store)
    rows = store.query(
        "SELECT action, entity_type, entity_id, actor FROM audit_log"
        " WHERE action LIKE 'pbm%' ORDER BY audit_id")
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        ("pbm_screening.record", "pbm_screening", "SCR-1", ACTOR),
        ("pbm_plan.record", "pbm_plan", "PLAN-1", ACTOR),
        ("pbm_salvage.record", "pbm_salvage", "SAL-1", ACTOR),
        ("pbm_episode.record", "pbm_episode", "EPI-1", ACTOR)]
