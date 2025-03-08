"""Persistence for neonatal patients, aliquot sets, and exposure.

Reserving a set splits the parent unit into real child component
units (``<parent>-N1`` ...), so vein-to-vein traceability, recall,
and expiry handling follow the aliquot bags themselves. The children
are born ``reserved`` for the one infant the set is dedicated to, so
general allocation can never take them; the parent becomes ``split``
and its remainder is recorded on the set, never returned to stock.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime

from veinline.blood import BloodGroup, ComponentType
from veinline.component_records import fetch_unit
from veinline.components import ComponentUnit
from veinline.failures import block
from veinline.neonatal import (
    AliquotPlan,
    AliquotStatus,
    NeonatalOrder,
    NeonatalPatient,
    NeonatalRequirements,
    UnitFacts,
    facts_from_unit,
    neonatal_refusal,
    plan_aliquots,
    rank_suitable,
    validate_neonatal_order,
    validate_patient,
)
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import require_aware


@dataclass(frozen=True)
class CmvResult:
    unit_id: str
    cmv_negative: bool
    tested_at: datetime
    tested_by: str


@dataclass(frozen=True)
class AliquotSet:
    set_id: str
    patient_ref: str
    parent_unit_id: str
    donor_id: str | None
    component_type: ComponentType
    blood_group: BloodGroup
    dose_ml: int
    aliquot_count: int
    dedicated: bool
    closed_system: bool
    irradiated_required: bool
    cmv_negative_required: bool
    max_age_days: int | None
    required_antigens: tuple[str, ...]
    remainder_ml: int
    status: str
    expires_at: datetime
    reserved_at: datetime
    reserved_by: str
    notes: str = ""


@dataclass(frozen=True)
class Aliquot:
    aliquot_id: str
    set_id: str
    patient_ref: str
    unit_id: str
    donor_id: str | None
    sequence: int
    volume_ml: int
    status: AliquotStatus
    expires_at: datetime
    issued_at: datetime | None = None
    issued_by: str = ""
    issue_id: str | None = None
    transfused_at: datetime | None = None
    transfusion_id: str | None = None
    transfused_volume_ml: int | None = None
    notes: str = ""


@dataclass(frozen=True)
class PlanResult:
    patient: NeonatalPatient
    order: NeonatalOrder
    chosen: UnitFacts | None
    plan: AliquotPlan | None
    refusals: tuple[tuple[str, int], ...]
    candidates_considered: int

    @property
    def suitable(self) -> bool:
        return self.chosen is not None


class NeonatalStore(Repository):
    """Neonatal patients and aliquot sets over a shared store."""

    def register_patient(self, patient: NeonatalPatient, *, actor: str) -> NeonatalPatient:
        with self._write(actor, at=patient.registered_at) as registrar:
            stored = validate_patient(replace(patient, registered_by=registrar))
            self._require_new("neonatal_patients", stored.patient_ref, "duplicate_patient")
            self._insert("neonatal_patients", stored)
            self._audit_event(registrar, "neonatal.patient_add", stored.patient_ref,
                              f"{stored.blood_group.value} {stored.weight_grams}g "
                              f"born {stored.date_of_birth.isoformat()}")
        return stored

    def get_patient(self, patient_ref: str) -> NeonatalPatient:
        return self._get("neonatal_patients", patient_ref.strip(), "patient_not_found",
                         NeonatalPatient)

    def list_patients(self, *, blood_group: BloodGroup | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[NeonatalPatient, ...]:
        return self._page("neonatal_patients", {"blood_group": blood_group}, "patient_ref",
                          NeonatalPatient, limit=limit, offset=offset)

    def record_cmv(self, unit_id: str, *, cmv_negative: bool, actor: str,
                   at: datetime) -> CmvResult:
        """Record a unit's CMV flag once; it is never overwritten.

        A second result that agrees is a duplicate and one that
        disagrees is a conflict for investigation, because quietly
        flipping the flag could release a unit to a neonate on the
        strength of whichever result was typed last.
        """
        with self._write(actor, at=at) as tester:
            fetch_unit(self._store, unit_id)
            existing = self._query_one(
                "SELECT * FROM neonatal_unit_cmv WHERE unit_id = ?", (unit_id,))
            if existing is not None:
                recorded = from_row(CmvResult, existing)
                if recorded.cmv_negative is cmv_negative:
                    block(f"CMV result already recorded for {unit_id}", "duplicate_cmv_result")
                block(f"CMV result for {unit_id} conflicts with the recorded flag",
                      "cmv_result_conflict")
            result = CmvResult(unit_id, cmv_negative, at, tester)
            self._insert("neonatal_unit_cmv", result)
            self._audit(tester, "neonatal.cmv_record", "component_unit", unit_id,
                        "cmv_negative" if cmv_negative else "cmv_positive")
        return result

    def _facts(self, component_type: ComponentType,
               unit_id: str | None) -> tuple[UnitFacts, ...]:
        """Candidate facts: one named unit, or every available unit."""
        if unit_id is not None:
            units: tuple[ComponentUnit, ...] = (fetch_unit(self._store, unit_id),)
        else:
            rows = self._query(
                "SELECT unit_id FROM component_units WHERE component_type = ?"
                " AND status = 'available' ORDER BY expires_at, unit_id",
                (component_type.value,))
            units = tuple(fetch_unit(self._store, str(row["unit_id"])) for row in rows)
        antigens: dict[str, set[str]] = {}
        for row in self._query(
                "SELECT unit_id, antigen FROM unit_antigen_results WHERE negative = 1"):
            antigens.setdefault(str(row["unit_id"]), set()).add(str(row["antigen"]))
        found: list[UnitFacts] = []
        for unit in units:
            donor_row = self._query_one(
                "SELECT donor_id FROM donations WHERE donation_id = ?", (unit.donation_id,))
            cmv_row = self._query_one(
                "SELECT cmv_negative FROM neonatal_unit_cmv WHERE unit_id = ?", (unit.unit_id,))
            found.append(facts_from_unit(
                unit,
                cmv_negative=None if cmv_row is None else bool(cmv_row["cmv_negative"]),
                antigen_negative=frozenset(antigens.get(unit.unit_id, set())),
                donor_id=None if donor_row is None else str(donor_row["donor_id"])))
        return tuple(found)

    def plan(self, patient_ref: str, component_type: ComponentType,
             requirements: NeonatalRequirements, *, at: datetime, aliquot_count: int = 4,
             requested_ml: int | None = None, unit_id: str | None = None,
             dedicated: bool = True, closed_system: bool = True) -> PlanResult:
        """Propose a set without writing: chosen unit, split, refusals."""
        require_aware(at)
        patient = self.get_patient(patient_ref)
        order = validate_neonatal_order(patient, component_type, requirements, at=at,
                                        aliquot_count=aliquot_count,
                                        requested_ml=requested_ml)
        candidates = self._facts(component_type, unit_id)
        ranked = rank_suitable(patient, order, candidates, at=at)
        refusals = Counter(code for candidate in candidates
                           if (code := neonatal_refusal(patient, order, candidate, at=at)))
        chosen = ranked[0] if ranked else None
        plan = None
        if chosen is not None:
            parent = fetch_unit(self._store, chosen.unit_id)
            plan = plan_aliquots(parent, aliquot_ml=order.aliquot_ml, count=aliquot_count,
                                 at=at, dedicated=dedicated, closed_system=closed_system)
        return PlanResult(patient, order, chosen, plan,
                          tuple(sorted(refusals.items())), len(candidates))
