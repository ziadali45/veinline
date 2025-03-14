"""Reserving a dedicated aliquot set splits the parent unit."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from neonatal_helpers import RC, STRICT, STRICT_K, add_parent
from veinline.blood import ComponentType
from veinline.component_records import fetch_unit, trace_unit
from veinline.components import ComponentStatus
from veinline.neonatal import AliquotStatus, NeonatalRequirements
from veinline.neonatal_store import NeonatalStore
from veinline.store import Store
from veinline.timeutil import format_datetime

pytest_plugins = ["neonatal_helpers"]

def test_reserve_splits_parent_into_reserved_aliquots(baby_store: Store) -> None:
    add_parent(baby_store, "U-1", donor_id="D-7")
    neonatal = NeonatalStore(baby_store)
    outcome = neonatal.reserve("BABY-1", RC, STRICT, actor=ACTOR, at=NOW, aliquot_count=4)
    aliquot_set = outcome.aliquot_set
    assert aliquot_set is not None and aliquot_set.set_id == "NEO-BABY-1-1"
    assert (aliquot_set.dose_ml, aliquot_set.remainder_ml, aliquot_set.donor_id) == (38, 13, "D-7")
    assert [a.unit_id for a in outcome.aliquots] == [f"U-1-N{i}" for i in range(1, 5)]
    assert all(a.status is AliquotStatus.RESERVED for a in outcome.aliquots)
    assert fetch_unit(baby_store, "U-1").status is ComponentStatus.SPLIT
    child = fetch_unit(baby_store, "U-1-N2")
    assert child.status is ComponentStatus.RESERVED and child.volume_ml == 38
    assert child.parent_unit_id == "U-1" and child.irradiated_at is not None
    lineage = trace_unit(baby_store, "U-1-N2")
    assert [unit.unit_id for unit in lineage.ancestors] == ["U-1"]
    assert neonatal.get_set(aliquot_set.set_id) == aliquot_set
    assert neonatal.get_aliquot("NEO-BABY-1-1-A3").sequence == 3
    assert len(neonatal.list_aliquots(patient_ref="BABY-1")) == 4
    # The parent is consumed: a second set finds nothing suitable.
    again = neonatal.reserve("BABY-1", RC, STRICT, actor=ACTOR, at=NOW, aliquot_count=4)
    assert again.aliquot_set is None and again.aliquots == ()
    assert baby_store.scalar("SELECT COUNT(*) FROM neonatal_aliquot_sets") == 1


def test_reserve_no_suitable_writes_nothing(baby_store: Store) -> None:
    add_parent(baby_store, "U-1", cmv_negative=False)
    outcome = NeonatalStore(baby_store).reserve("BABY-1", RC, STRICT, actor=ACTOR, at=NOW)
    assert outcome.aliquot_set is None
    assert dict(outcome.plan_result.refusals) == {"cmv_requirement_unmet": 1}
    assert fetch_unit(baby_store, "U-1").status is ComponentStatus.AVAILABLE
    assert baby_store.scalar("SELECT COUNT(*) FROM neonatal_aliquots") == 0


def test_reserve_open_system_and_antigen_requirement(baby_store: Store) -> None:
    add_parent(baby_store, "U-1")
    baby_store.execute("INSERT INTO unit_antigen_results (unit_id, antigen, negative, tested_at,"
                  " tested_by) VALUES ('U-1', 'K', 1, ?, ?)", (format_datetime(NOW), ACTOR))
    outcome = NeonatalStore(baby_store).reserve(
        "BABY-1", RC, STRICT_K, actor=ACTOR, at=NOW, aliquot_count=4,
        closed_system=False, set_id="SET-9", notes="satellite packs")
    assert outcome.aliquot_set is not None
    assert outcome.aliquot_set.expires_at == NOW + timedelta(hours=24)
    assert outcome.aliquot_set.requirements.required_antigens == ("K",)
    assert fetch_unit(baby_store, "U-1-N1").expires_at == NOW + timedelta(hours=24)
    refused("aliquot_set_not_found", lambda: NeonatalStore(baby_store).get_set("SET-404"))
    refused("aliquot_not_found", lambda: NeonatalStore(baby_store).get_aliquot("SET-404-A1"))


def test_reserve_plasma_for_older_infant(baby_store: Store) -> None:
    # Plasma is not cellular: a 4-day-old still needs no irradiation,
    # CMV flag, or freshness limit, and the dose is 10 ml/kg.
    add_parent(baby_store, "U-P", donor_id="D-11", volume_ml=130, irradiated=False,
               cmv_negative=None, component_type="plasma", collected_days_ago=60)
    outcome = NeonatalStore(baby_store).reserve(
        "BABY-1", ComponentType.PLASMA, NeonatalRequirements(), actor=ACTOR, at=NOW,
        aliquot_count=5)
    assert outcome.aliquot_set is not None
    assert outcome.aliquot_set.dose_ml == 25
    assert [a.volume_ml for a in outcome.aliquots] == [25, 25, 25, 25, 25]
    assert outcome.aliquot_set.remainder_ml == 0
    sets = NeonatalStore(baby_store).list_sets(patient_ref="BABY-1")
    assert [entry.set_id for entry in sets] == ["NEO-BABY-1-1"]
    assert NeonatalStore(baby_store).list_sets(patient_ref="BABY-9") == ()


def test_reserve_platelets_open_system_expires_in_four_hours(baby_store: Store) -> None:
    add_parent(baby_store, "U-T", donor_id="D-12", volume_ml=130, irradiated=False,
               component_type="platelets", collected_days_ago=2)
    requirements = NeonatalRequirements(cmv_negative=True, max_age_days=7)
    outcome = NeonatalStore(baby_store).reserve(
        "BABY-1", ComponentType.PLATELETS, requirements, actor=ACTOR, at=NOW,
        aliquot_count=5, closed_system=False)
    assert outcome.aliquot_set is not None
    assert outcome.aliquot_set.dose_ml == 25
    assert outcome.aliquot_set.expires_at == NOW + timedelta(hours=4)
