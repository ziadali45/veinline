"""Neonatal aliquot set, aliquot, and exposure records.

Split from veinline.neonatal_store, which keeps the store and
re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline import neonatal as neo
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentUnit
from veinline.records import Noted


@dataclass(frozen=True)
class CmvResult:
    unit_id: str
    cmv_negative: bool
    tested_at: datetime
    tested_by: str


@dataclass(frozen=True)
class _ForInfant:
    """Fields every aliquot record shares: whose, whose blood, until when."""

    patient_ref: str
    donor_id: str | None
    expires_at: datetime


@dataclass(frozen=True)
class AliquotSet(_ForInfant, Noted):
    set_id: str
    parent_unit_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    dose_ml: int
    aliquot_count: int
    dedicated: bool
    closed_system: bool
    requirements: neo.NeonatalRequirements
    remainder_ml: int
    status: str
    reserved_at: datetime
    reserved_by: str


@dataclass(frozen=True)
class Aliquot(_ForInfant, Noted):
    aliquot_id: str
    set_id: str
    unit_id: str
    sequence: int
    volume_ml: int
    status: neo.AliquotStatus
    issued_at: datetime | None = None
    issued_by: str = ""
    issue_id: str | None = None
    transfused_at: datetime | None = None
    transfusion_id: str | None = None
    transfused_volume_ml: int | None = None


@dataclass(frozen=True)
class PlanResult:
    patient: neo.NeonatalPatient
    order: neo.NeonatalOrder
    chosen: neo.UnitFacts | None
    plan: neo.AliquotPlan | None
    parent: ComponentUnit | None
    refusals: tuple[tuple[str, int], ...]
    candidates_considered: int

    @property
    def suitable(self) -> bool:
        return self.chosen is not None

    def split(self) -> tuple[neo.UnitFacts, neo.AliquotPlan] | None:
        if self.chosen is None or self.plan is None:
            return None
        return self.chosen, self.plan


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


