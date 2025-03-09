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
from veinline.component_records import ensure_new_unit_id, fetch_unit, insert_unit
from veinline.components import ComponentStatus, ComponentUnit
from veinline.failures import block, missing, reject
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
from veinline.timeutil import format_datetime, require_aware, stored_datetime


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


@dataclass(frozen=True)
class ReserveOutcome:
    """A reserve attempt: no suitable unit is an answer, not an error."""

    plan_result: PlanResult
    aliquot_set: AliquotSet | None
    aliquots: tuple[Aliquot, ...]


@dataclass(frozen=True)
class ExposureReport:
    """Donor exposure for one infant: the point of dedicated sets."""

    patient_ref: str
    distinct_donors: int
    exposed_donor_ids: tuple[str, ...]
    reserved_donor_ids: tuple[str, ...]
    aliquot_sets: int
    reserved_aliquots: int
    issued_aliquots: int
    transfused_aliquots: int
    transfused_ml: int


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

    def reserve(self, patient_ref: str, component_type: ComponentType,
                requirements: NeonatalRequirements, *, actor: str, at: datetime,
                aliquot_count: int = 4, requested_ml: int | None = None,
                unit_id: str | None = None, dedicated: bool = True,
                closed_system: bool = True, set_id: str | None = None,
                notes: str = "") -> ReserveOutcome:
        """Reserve a dedicated set, splitting the parent into aliquots.

        Selection is re-run inside the write transaction, so the unit
        split is suitable at the moment it is taken. When nothing is
        suitable the outcome carries the plan and its refusal counts
        and nothing is written; the CLI turns that into exit 1.
        """
        with self._write(actor, at=at) as reserver:
            result = self.plan(patient_ref, component_type, requirements, at=at,
                               aliquot_count=aliquot_count, requested_ml=requested_ml,
                               unit_id=unit_id, dedicated=dedicated,
                               closed_system=closed_system)
            if result.chosen is None or result.plan is None:
                return ReserveOutcome(result, None, ())
            chosen, plan, order = result.chosen, result.plan, result.order
            new_set_id = set_id or self._next_derived_id(
                "neonatal_aliquot_sets", "patient_ref", result.patient.patient_ref, "NEO")
            self._require_new("neonatal_aliquot_sets", new_set_id, "duplicate_aliquot_set")
            aliquot_set = AliquotSet(
                new_set_id, result.patient.patient_ref, chosen.unit_id, chosen.donor_id,
                component_type, chosen.blood_group, order.aliquot_ml, aliquot_count,
                dedicated, closed_system, order.requirements.irradiated,
                order.requirements.cmv_negative, order.requirements.max_age_days,
                order.requirements.required_antigens, plan.remainder_ml, "reserved",
                plan.expires_at, at, reserver, notes.strip())
            self._insert("neonatal_aliquot_sets", aliquot_set)
            parent = fetch_unit(self._store, chosen.unit_id)
            aliquots = tuple(self._split_aliquot(aliquot_set, parent, sequence,
                                                 volume_ml=volume, at=at, actor=reserver)
                             for sequence, volume in enumerate(plan.volumes_ml, start=1))
            moved = self._update_guarded("component_units", parent.unit_id,
                                         {"status": ComponentStatus.SPLIT.value},
                                         ("status", ComponentStatus.AVAILABLE.value))
            if moved != 1:
                block(f"{parent.unit_id} was taken while reserving", "unit_not_available")
            self._audit_event(reserver, "neonatal.reserve", new_set_id,
                              f"{aliquot_count} x {order.aliquot_ml}ml from {chosen.unit_id} "
                              f"for {result.patient.patient_ref}; "
                              f"remainder {plan.remainder_ml}ml not re-stocked")
            return ReserveOutcome(result, aliquot_set, aliquots)

    def _split_aliquot(self, aliquot_set: AliquotSet, parent: ComponentUnit, sequence: int,
                       *, volume_ml: int, at: datetime, actor: str) -> Aliquot:
        child_id = ensure_new_unit_id(self._store, f"{parent.unit_id}-N{sequence}")
        child = replace(parent, unit_id=child_id, parent_unit_id=parent.unit_id,
                        status=ComponentStatus.RESERVED, volume_ml=volume_ml, created_at=at,
                        expires_at=aliquot_set.expires_at, discard_reason=None,
                        notes=f"neonatal aliquot {sequence} of {aliquot_set.set_id} "
                              f"for {aliquot_set.patient_ref}")
        insert_unit(self._store, child)
        self._execute("INSERT INTO component_parents (child_unit_id, parent_unit_id, relation)"
                      " VALUES (?, ?, 'neonatal_aliquot')", (child_id, parent.unit_id))
        aliquot = Aliquot(f"{aliquot_set.set_id}-A{sequence}", aliquot_set.set_id,
                          aliquot_set.patient_ref, child_id, aliquot_set.donor_id, sequence,
                          volume_ml, AliquotStatus.RESERVED, aliquot_set.expires_at)
        self._insert("neonatal_aliquots", aliquot)
        self._audit(actor, "neonatal.aliquot", "component_unit", child_id,
                    f"{volume_ml}ml from {parent.unit_id} in {aliquot_set.set_id}")
        return aliquot

    def get_set(self, set_id: str) -> AliquotSet:
        return self._get("neonatal_aliquot_sets", set_id.strip(), "aliquot_set_not_found",
                         AliquotSet)

    def get_aliquot(self, aliquot_id: str) -> Aliquot:
        return self._get("neonatal_aliquots", aliquot_id.strip(), "aliquot_not_found", Aliquot)

    def list_aliquots(self, *, patient_ref: str | None = None, set_id: str | None = None,
                      status: AliquotStatus | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[Aliquot, ...]:
        filters: dict[str, object] = {"patient_ref": patient_ref, "set_id": set_id,
                                      "status": status}
        return self._page("neonatal_aliquots", filters, "set_id, sequence", Aliquot,
                          limit=limit, offset=offset)

    def record_issue(self, aliquot_id: str, *, actor: str, at: datetime,
                     issue_id: str | None = None, notes: str = "") -> Aliquot:
        """Issue one reserved aliquot, optionally linking an issue note.

        With ``issue_id`` the aliquot unit must already be on that
        issue for this patient (the hospital-order path issued it);
        without one, the aliquot unit itself moves reserved -> issued.
        Either way the aliquot row records which path was taken.
        """
        with self._write(actor, at=at) as issuer:
            aliquot = self.get_aliquot(aliquot_id)
            if aliquot.status is not AliquotStatus.RESERVED:
                block(f"aliquot {aliquot_id} is {aliquot.status.value}, not reserved",
                      "aliquot_not_reserved")
            if at >= aliquot.expires_at:
                block(f"aliquot {aliquot_id} expired {aliquot.expires_at.isoformat()}",
                      "aliquot_expired")
            issued_at = at
            if issue_id is not None:
                issued_at = self._linked_issue_moment(aliquot, issue_id, at)
            else:
                moved = self._update_guarded(
                    "component_units", aliquot.unit_id,
                    {"status": ComponentStatus.ISSUED.value},
                    ("status", ComponentStatus.RESERVED.value))
                if moved != 1:
                    block(f"unit {aliquot.unit_id} is not reserved", "unit_not_reserved")
            self._update("neonatal_aliquots", aliquot.aliquot_id, {
                "status": AliquotStatus.ISSUED.value,
                "issued_at": format_datetime(issued_at), "issued_by": issuer,
                "issue_id": issue_id, "notes": notes.strip() or aliquot.notes})
            self._audit_event(issuer, "neonatal.issue", aliquot.aliquot_id,
                              f"{aliquot.unit_id} for {aliquot.patient_ref}"
                              + (f" on {issue_id}" if issue_id else ""))
        return self.get_aliquot(aliquot_id)

    def _linked_issue_moment(self, aliquot: Aliquot, issue_id: str, at: datetime) -> datetime:
        row = self._query_one(
            "SELECT i.issued_at, ol.patient_ref FROM issue_units iu"
            " JOIN issues i ON i.issue_id = iu.issue_id"
            " JOIN order_lines ol ON ol.line_id = iu.line_id"
            " WHERE iu.issue_id = ? AND iu.unit_id = ?", (issue_id, aliquot.unit_id))
        if row is None:
            block(f"unit {aliquot.unit_id} is not on issue {issue_id}", "issue_unit_mismatch")
        if str(row["patient_ref"]) != aliquot.patient_ref:
            block(f"issue {issue_id} names {row['patient_ref']}, not {aliquot.patient_ref}",
                  "recipient_mismatch")
        unit = fetch_unit(self._store, aliquot.unit_id)
        if unit.status is not ComponentStatus.ISSUED:
            block(f"unit {aliquot.unit_id} is {unit.status.value}, not issued",
                  "unit_not_issued")
        issued_at = stored_datetime(str(row["issued_at"]))
        if at < issued_at:
            block("aliquot issue precedes the issue note", "issue_before_issue_note")
        return issued_at

    def record_transfusion(self, aliquot_id: str, *, actor: str, at: datetime,
                           volume_ml: int | None = None, transfusion_id: str | None = None,
                           notes: str = "") -> Aliquot:
        """Record an issued aliquot transfused, linking a record if any.

        With ``transfusion_id`` the existing transfusion record must
        name this unit, this patient, and the same volume; the stored
        moment then governs. Without one, this row is the record.
        """
        with self._write(actor, at=at) as recorder:
            aliquot = self.get_aliquot(aliquot_id)
            if aliquot.status is not AliquotStatus.ISSUED:
                block(f"aliquot {aliquot_id} is {aliquot.status.value}, not issued",
                      "aliquot_not_issued")
            volume = aliquot.volume_ml if volume_ml is None else volume_ml
            if volume < 1 or volume > aliquot.volume_ml:
                reject(f"volume {volume}ml outside 1..{aliquot.volume_ml} for {aliquot_id}",
                       "volume_exceeds_aliquot")
            moment = at
            if transfusion_id is not None:
                moment = self._linked_transfusion_moment(aliquot, transfusion_id, volume)
            if aliquot.issued_at is not None and moment < aliquot.issued_at:
                block("transfusion precedes issue", "transfusion_before_issue")
            if moment > aliquot.expires_at:
                block(f"aliquot {aliquot_id} expired {aliquot.expires_at.isoformat()}",
                      "aliquot_expired")
            self._update("neonatal_aliquots", aliquot.aliquot_id, {
                "status": AliquotStatus.TRANSFUSED.value,
                "transfused_at": format_datetime(moment),
                "transfusion_id": transfusion_id, "transfused_volume_ml": volume,
                "notes": notes.strip() or aliquot.notes})
            self._audit_event(recorder, "neonatal.transfuse", aliquot.aliquot_id,
                              f"{volume}ml of {aliquot.unit_id} to {aliquot.patient_ref}")
        return self.get_aliquot(aliquot_id)

    def _linked_transfusion_moment(self, aliquot: Aliquot, transfusion_id: str,
                                   volume_ml: int) -> datetime:
        row = self._query_one("SELECT * FROM transfusions WHERE transfusion_id = ?",
                              (transfusion_id,))
        if row is None:
            missing(f"transfusion {transfusion_id} not found", "transfusion_not_found")
        if (str(row["unit_id"]) != aliquot.unit_id
                or str(row["recipient_ref"]) != aliquot.patient_ref
                or int(row["volume_ml"]) != volume_ml):
            block(f"transfusion {transfusion_id} does not describe this aliquot",
                  "transfusion_link_mismatch")
        return stored_datetime(str(row["transfused_at"]))

    def exposure(self, patient_ref: str) -> ExposureReport:
        """Distinct donors the infant was exposed to, plus what is held.

        Exposure counts issued and transfused aliquots (blood that
        left for this baby); reserved aliquots are reported apart so
        a dedicated set still on the shelf is not counted as exposure
        already incurred.
        """
        patient = self.get_patient(patient_ref)
        aliquots = self.list_aliquots(patient_ref=patient.patient_ref, limit=1000)
        exposed = sorted({a.donor_id for a in aliquots if a.donor_id is not None
                          and a.status is not AliquotStatus.RESERVED})
        reserved = sorted({a.donor_id for a in aliquots if a.donor_id is not None
                           and a.status is AliquotStatus.RESERVED})
        counts = Counter(a.status for a in aliquots)
        return ExposureReport(
            patient.patient_ref, len(exposed), tuple(exposed), tuple(reserved),
            len({a.set_id for a in aliquots}), counts[AliquotStatus.RESERVED],
            counts[AliquotStatus.ISSUED], counts[AliquotStatus.TRANSFUSED],
            sum(a.transfused_volume_ml or 0 for a in aliquots))
