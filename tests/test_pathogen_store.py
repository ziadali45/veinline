"""PRT store: treatment linkage, quality checks, summary, audit."""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

from conftest import ACTOR, NOW, refused, seed_donation, seed_unit
from pathogen_helpers import CHECKED_AT, COLLECTED_AT, TREATED_AT
from veinline import pathogen
from veinline.blood import ComponentType
from veinline.pathogen_store import PathogenStore
from veinline.store import Store

AMOTOSALEN = pathogen.PrtMethod.AMOTOSALEN_UVA
RIBOFLAVIN = pathogen.PrtMethod.RIBOFLAVIN_UV
METHYLENE_BLUE = pathogen.PrtMethod.METHYLENE_BLUE
PLATELET_EXPIRY = COLLECTED_AT + timedelta(days=7)


def seed_platelets(store: Store, unit_id: str = "DON-1-PLT1", volume_ml: int = 300) -> str:
    seed_donation(store)
    seed_unit(store, unit_id, "DON-1", component_type="platelets", volume_ml=volume_ml,
              collected_at=COLLECTED_AT, expires_at=PLATELET_EXPIRY)
    return unit_id


def seed_plasma(store: Store, unit_id: str = "DON-1-PLS1", volume_ml: int = 280) -> str:
    if not store.exists("SELECT 1 FROM donations WHERE donation_id = 'DON-1'"):
        seed_donation(store)
    seed_unit(store, unit_id, "DON-1", component_type="plasma", volume_ml=volume_ml,
              collected_at=COLLECTED_AT, expires_at=COLLECTED_AT + timedelta(days=365))
    return unit_id


def treat_platelets(store: Store, unit_id: str = "DON-1-PLT1",
                    treatment_id: str = "PRT-1") -> object:
    return PathogenStore(store).treat(
        treatment_id, unit_id, AMOTOSALEN, volume_ml=None, illumination_minutes=Fraction(4),
        treated_at=TREATED_AT, actor=ACTOR)


def test_treat_links_unit_caps_expiry_and_audits(store: Store) -> None:
    seed_platelets(store)
    early = COLLECTED_AT + timedelta(days=1)
    detail = PathogenStore(store).treat(
        "PRT-1", "DON-1-PLT1", AMOTOSALEN, volume_ml=300, illumination_minutes=Fraction(9, 2),
        treated_at=early, notes="batch A", actor=ACTOR)
    assert detail.treatment is not None
    assert detail.treatment.dose_umol == Fraction(45)
    assert detail.treatment.treated_by == ACTOR
    assert detail.treatment.expiry_after == early + timedelta(days=5)
    assert detail.unit.expires_at == early + timedelta(days=5)
    assert detail.assessment.reason_codes == ("quality_check_missing",)
    rows = store.query("SELECT action, entity_type, entity_id, actor FROM audit_log"
                       " WHERE action LIKE 'pathogen%' ORDER BY audit_id")
    assert [(row["action"], row["entity_type"], row["entity_id"]) for row in rows] == [
        ("pathogen_treatment.record", "pathogen_treatment", "PRT-1"),
        ("pathogen_treatment.applied", "component_unit", "DON-1-PLT1")]
    assert all(row["actor"] == ACTOR for row in rows)


def test_treat_refusals(store: Store) -> None:
    seed_platelets(store)
    pathogen_store = PathogenStore(store)
    refused("unit_not_found", lambda: pathogen_store.treat(
        "PRT-1", "NOPE-1", AMOTOSALEN, volume_ml=None, illumination_minutes=Fraction(4),
        treated_at=TREATED_AT, actor=ACTOR))
    refused("blank_actor", lambda: pathogen_store.treat(
        "PRT-1", "DON-1-PLT1", AMOTOSALEN, volume_ml=None, illumination_minutes=Fraction(4),
        treated_at=TREATED_AT, actor=" "))
    refused("method_not_applicable", lambda: pathogen_store.treat(
        "PRT-1", "DON-1-PLT1", METHYLENE_BLUE, volume_ml=None,
        illumination_minutes=Fraction(20), treated_at=TREATED_AT, actor=ACTOR))
    refused("volume_mismatch", lambda: pathogen_store.treat(
        "PRT-1", "DON-1-PLT1", AMOTOSALEN, volume_ml=290, illumination_minutes=Fraction(4),
        treated_at=TREATED_AT, actor=ACTOR))
    treat_platelets(store)
    refused("duplicate_treatment", lambda: treat_platelets(store, treatment_id="PRT-1"))
    refused("already_treated", lambda: treat_platelets(store, treatment_id="PRT-2"))


def test_quality_check_flow_and_latest_decides(store: Store) -> None:
    seed_platelets(store)
    treat_platelets(store)
    pathogen_store = PathogenStore(store)
    failed = pathogen_store.record_quality_check(
        "QC-1", "DON-1-PLT1", checked_at=CHECKED_AT, pre_platelet_yield=Fraction(320),
        post_platelet_yield=Fraction(200), actor=ACTOR)
    assert failed.verdict is not None and not failed.verdict.passed
    assert failed.assessment.reason_codes == ("quality_check_failed",)
    passed = pathogen_store.record_quality_check(
        "QC-2", "DON-1-PLT1", checked_at=CHECKED_AT + timedelta(hours=1),
        pre_platelet_yield=Fraction(320), post_platelet_yield=Fraction(288), actor=ACTOR)
    assert passed.assessment.eligible
    assert [check.check_id for check in pathogen_store.list_checks("DON-1-PLT1")] == \
        ["QC-1", "QC-2"]
    detail = pathogen_store.detail("DON-1-PLT1", CHECKED_AT + timedelta(hours=2))
    assert detail.latest_check is not None and detail.latest_check.check_id == "QC-2"
    actions = [row["action"] for row in store.query(
        "SELECT action FROM audit_log WHERE entity_type = 'pathogen_quality_check'"
        " ORDER BY audit_id")]
    assert actions == ["pathogen_quality_check.record"] * 2


def test_quality_check_refusals(store: Store) -> None:
    seed_platelets(store)
    pathogen_store = PathogenStore(store)
    refused("unit_not_found", lambda: pathogen_store.record_quality_check(
        "QC-1", "NOPE-1", checked_at=CHECKED_AT, haemolysis_percent=Fraction(1, 2),
        actor=ACTOR))
    refused("no_treatment", lambda: pathogen_store.record_quality_check(
        "QC-1", "DON-1-PLT1", checked_at=CHECKED_AT, pre_platelet_yield=Fraction(320),
        post_platelet_yield=Fraction(288), actor=ACTOR))
    treat_platelets(store)
    refused("check_before_treatment", lambda: pathogen_store.record_quality_check(
        "QC-1", "DON-1-PLT1", checked_at=TREATED_AT - timedelta(minutes=1),
        pre_platelet_yield=Fraction(320), post_platelet_yield=Fraction(288), actor=ACTOR))
    refused("yield_pair_incomplete", lambda: pathogen_store.record_quality_check(
        "QC-1", "DON-1-PLT1", checked_at=CHECKED_AT, haemolysis_percent=Fraction(1, 2),
        actor=ACTOR))
    pathogen_store.record_quality_check(
        "QC-1", "DON-1-PLT1", checked_at=CHECKED_AT, pre_platelet_yield=Fraction(320),
        post_platelet_yield=Fraction(288), actor=ACTOR)
    refused("duplicate_quality_check", lambda: pathogen_store.record_quality_check(
        "QC-1", "DON-1-PLT1", checked_at=CHECKED_AT, pre_platelet_yield=Fraction(320),
        post_platelet_yield=Fraction(288), actor=ACTOR))
    refused("unit_not_found", lambda: pathogen_store.list_checks("NOPE-1"))
    refused("unit_not_found", lambda: pathogen_store.detail("NOPE-1", NOW))


def test_untreated_detail_and_empty_summary(store: Store) -> None:
    seed_platelets(store)
    pathogen_store = PathogenStore(store)
    detail = pathogen_store.detail("DON-1-PLT1", NOW)
    assert detail.treatment is None and detail.latest_check is None
    assert detail.assessment.reason_codes == ("no_treatment",)
    assert pathogen_store.list_checks("DON-1-PLT1") == ()
    summary = pathogen_store.summary(at=NOW)
    assert summary.total_treatments == 0 and summary.by_method == {}
    assert summary.mean_yield_loss_percent is None
    assert summary.max_haemolysis_percent is None
    assert summary.releasable == 0


def test_summary_aggregates_exactly(store: Store) -> None:
    seed_platelets(store)
    seed_plasma(store)
    seed_unit(store, "DON-1-PLT2", "DON-1", component_type="platelets", volume_ml=200,
              collected_at=COLLECTED_AT, expires_at=PLATELET_EXPIRY)
    pathogen_store = PathogenStore(store)
    treat_platelets(store)
    pathogen_store.treat("PRT-2", "DON-1-PLS1", METHYLENE_BLUE, volume_ml=None,
                         illumination_minutes=Fraction(20), treated_at=TREATED_AT, actor=ACTOR)
    pathogen_store.treat("PRT-3", "DON-1-PLT2", RIBOFLAVIN, volume_ml=None,
                         illumination_minutes=Fraction(10), treated_at=TREATED_AT, actor=ACTOR)
    pathogen_store.record_quality_check(
        "QC-1", "DON-1-PLT1", checked_at=CHECKED_AT, pre_platelet_yield=Fraction(320),
        post_platelet_yield=Fraction(288), haemolysis_percent=Fraction(1, 2), actor=ACTOR)
    pathogen_store.record_quality_check(
        "QC-2", "DON-1-PLS1", checked_at=CHECKED_AT, haemolysis_percent=Fraction(9, 10),
        actor=ACTOR)
    summary = pathogen_store.summary(at=CHECKED_AT)
    assert summary.total_treatments == 3
    assert summary.by_method == {"amotosalen_uva": 1, "methylene_blue": 1, "riboflavin_uv": 1}
    assert summary.by_component == {"platelets": 2, "plasma": 1}
    assert (summary.quality_checks, summary.checks_passed, summary.checks_failed) == (2, 1, 1)
    assert summary.treatments_without_check == 1
    assert summary.mean_yield_loss_percent == Fraction(10)
    assert summary.max_haemolysis_percent == Fraction(9, 10)
    assert summary.expiry_capped == 1  # methylene-blue plasma only
    assert summary.releasable == 1
    plasma_only = pathogen_store.summary(component_type=ComponentType.PLASMA, at=CHECKED_AT)
    assert plasma_only.total_treatments == 1 and plasma_only.releasable == 0
    assert plasma_only.mean_yield_loss_percent is None
    riboflavin = pathogen_store.summary(method=RIBOFLAVIN, at=CHECKED_AT)
    assert riboflavin.total_treatments == 1 and riboflavin.treatments_without_check == 1
    listed = pathogen_store.list_treatments(component_type=ComponentType.PLATELETS)
    assert [treatment.treatment_id for treatment in listed] == ["PRT-1", "PRT-3"]
    assert pathogen_store.list_treatments(method=METHYLENE_BLUE)[0].unit_id == "DON-1-PLS1"
