"""Patient registration, CMV flags, and read-only aliquot planning."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from neonatal_helpers import RC, STRICT, add_baby, add_parent
from veinline.blood import BloodGroup
from veinline.neonatal import NeonatalRequirements
from veinline.neonatal_store import NeonatalStore
from veinline.store import Store

pytest_plugins = ["neonatal_helpers"]

def test_register_and_list_patients(store: Store) -> None:
    baby = add_baby(store)
    add_baby(store, "BABY-2", group=BloodGroup.A_POS, weight_grams=3200)
    neonatal = NeonatalStore(store)
    assert neonatal.get_patient(" BABY-1 ") == baby
    assert [p.patient_ref for p in neonatal.list_patients()] == ["BABY-1", "BABY-2"]
    assert [p.patient_ref for p in neonatal.list_patients(
        blood_group=BloodGroup.A_POS)] == ["BABY-2"]
    refused("duplicate_patient", lambda: add_baby(store))
    refused("patient_not_found", lambda: neonatal.get_patient("BABY-9"))
    trail = store.audit_trail("neonatal", "BABY-1")
    assert trail[0]["action"] == "neonatal.patient_add"


def test_cmv_flag_recorded_once(store: Store) -> None:
    add_parent(store, cmv_negative=None)
    neonatal = NeonatalStore(store)
    result = neonatal.record_cmv("U-1", cmv_negative=True, actor=ACTOR, at=NOW)
    assert result.cmv_negative and result.tested_by == ACTOR
    refused("duplicate_cmv_result",
            lambda: neonatal.record_cmv("U-1", cmv_negative=True, actor=ACTOR, at=NOW))
    refused("cmv_result_conflict",
            lambda: neonatal.record_cmv("U-1", cmv_negative=False, actor=ACTOR, at=NOW))
    refused("unit_not_found",
            lambda: neonatal.record_cmv("U-9", cmv_negative=True, actor=ACTOR, at=NOW))


def test_plan_chooses_suitable_and_reports_refusals(baby_store: Store) -> None:
    add_parent(baby_store, "U-OLD", donor_id="D-2", collected_days_ago=10)
    add_parent(baby_store, "U-CMV", donor_id="D-3", cmv_negative=None)
    add_parent(baby_store, "U-GOOD", donor_id="D-4")
    result = NeonatalStore(baby_store).plan("BABY-1", RC, STRICT, at=NOW, aliquot_count=4)
    assert result.suitable and result.chosen is not None
    assert result.chosen.unit_id == "U-GOOD" and result.chosen.donor_id == "D-4"
    assert result.plan is not None and result.plan.volumes_ml == (38,) * 4
    assert result.candidates_considered == 3
    assert dict(result.refusals) == {"cmv_requirement_unmet": 1, "unit_too_old": 1}
    # Planning writes nothing.
    assert baby_store.scalar("SELECT COUNT(*) FROM neonatal_aliquot_sets") == 0


def test_plan_no_suitable_unit(baby_store: Store) -> None:
    add_parent(baby_store, "U-1", irradiated=False)
    result = NeonatalStore(baby_store).plan("BABY-1", RC, STRICT, at=NOW)
    assert not result.suitable and result.plan is None
    assert dict(result.refusals) == {"irradiation_requirement_unmet": 1}
    named = NeonatalStore(baby_store).plan("BABY-1", RC, STRICT, at=NOW, unit_id="U-1")
    assert named.candidates_considered == 1 and not named.suitable
    refused("unit_not_found",
            lambda: NeonatalStore(baby_store).plan("BABY-1", RC, STRICT, at=NOW, unit_id="U-9"))
    refused("neonatal_irradiation_required", lambda: NeonatalStore(baby_store).plan(
        "BABY-1", RC, NeonatalRequirements(cmv_negative=True, max_age_days=7), at=NOW))


def test_update_weight_changes_later_doses(baby_store: Store) -> None:
    neonatal = NeonatalStore(baby_store)
    updated = neonatal.update_weight("BABY-1", 3200, actor=ACTOR,
                                     at=NOW + timedelta(days=6))
    assert updated.weight_grams == 3200
    assert neonatal.get_patient("BABY-1").weight_grams == 3200
    add_parent(baby_store, "U-1", volume_ml=200, collected_days_ago=2)
    result = neonatal.plan("BABY-1", RC, STRICT, at=NOW + timedelta(days=6),
                           aliquot_count=4)
    assert result.order.aliquot_ml == 48  # 3.2 kg x 15 ml/kg, exact
    refused("weight_before_registration", lambda: neonatal.update_weight(
        "BABY-1", 3300, actor=ACTOR, at=NOW - timedelta(days=1)))
    refused("weight_grams_out_of_range", lambda: neonatal.update_weight(
        "BABY-1", 100, actor=ACTOR, at=NOW))
    trail = baby_store.audit_trail("neonatal", "BABY-1")
    assert any(row["action"] == "neonatal.patient_weight" for row in trail)
