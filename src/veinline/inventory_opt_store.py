"""Persistence for inventory optimisation policies and simulations.

A recorded policy is a snapshot judgement: demand over complete
past days (reporting series, ending yesterday), exact par
arithmetic, and the shelf as found. Later movement never rewrites
it. Simulation runs store beside their policy with exact rates.
Every write carries actor and audit row in one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.failures import reject
from veinline.inventory_opt import (
    AgeBucket,
    AgedUnit,
    AgeProfile,
    ParLevel,
    PolicySimulation,
    StockAssessment,
    SubstitutionCover,
    age_bucket,
    age_profile,
    assess_stock,
    par_level,
    simulate_policy,
    substitution_cover,
)
from veinline.records import RecordT
from veinline.reporting_store import ReportingStore
from veinline.repository import Repository
from veinline.timeutil import format_datetime, require_aware, stored_datetime
from veinline.validation import cleaned_record, require_identifier

DEFAULT_HISTORY_DAYS, DEFAULT_LEAD_DAYS, DEFAULT_REVIEW_DAYS = 28, 2, 7
DEFAULT_SERVICE_LEVEL = Fraction(95, 100)


@dataclass(frozen=True, kw_only=True)
class _Recorded:
    """Snapshot fields every inventory-opt record carries."""

    history_days: int
    recorded_at: datetime
    actor: str
    notes: str = ""


@dataclass(frozen=True, kw_only=True)
class PolicyRecord(_Recorded):
    """One recorded par policy; fractions stored as exact text."""

    policy_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    lead_days: int
    review_days: int
    service_level: Fraction
    mean_daily: Fraction
    variance_daily: Fraction
    safety_stock: int
    reorder_point: int
    order_up_to: int
    available_units: int
    below_par: bool


@dataclass(frozen=True)
class ParAssessment:
    """A recorded policy with its derivation and shelf judgement."""

    record: PolicyRecord
    policy: ParLevel
    assessment: StockAssessment
    substitution: SubstitutionCover


class InventoryOptStore(Repository):
    """Par policies, simulation runs, and shelf age profiles."""

    def record_par(self, policy_id: str, component_type: ComponentType,
                   blood_group: BloodGroup, *, at: datetime,
                   history_days: int = DEFAULT_HISTORY_DAYS,
                   lead_days: int = DEFAULT_LEAD_DAYS,
                   review_days: int = DEFAULT_REVIEW_DAYS,
                   service_level: Fraction = DEFAULT_SERVICE_LEVEL,
                   notes: str = "", actor: str) -> ParAssessment:
        """Derive and record a par policy for one cell at ``at``.

        Demand is issued units over the ``history_days`` complete
        days before ``at``; available stock is unexpired available
        units at ``at``. Substitution cover counts every compatible
        group's shelf for the same component.
        """
        with self._write(actor, at) as recorder:
            self._require_new("inventory_opt_policies", policy_id,
                              "duplicate_policy")
            policy = par_level(self._demand_units(component_type, blood_group,
                                                  at, history_days),
                               lead_days=lead_days, review_days=review_days,
                               service_level=service_level)
            shelf = self._shelf_by_group(component_type, at)
            available = shelf.get(blood_group, 0)
            assessment = assess_stock(available, policy)
            record = cleaned_record(PolicyRecord(
                policy_id=policy_id, component_type=component_type,
                blood_group=blood_group, lead_days=policy.lead_days,
                review_days=policy.review_days, history_days=history_days,
                service_level=service_level, mean_daily=policy.stats.mean_daily,
                variance_daily=policy.stats.variance_daily,
                safety_stock=policy.protection_safety_stock,
                reorder_point=policy.reorder_point,
                order_up_to=policy.order_up_to, available_units=available,
                below_par=assessment.below_par, recorded_at=at,
                actor=recorder, notes=notes), policy_id=require_identifier)
            self._insert("inventory_opt_policies", record)
            detail = (f"{component_type.value}/{blood_group.value} par "
                      f"{policy.par_level} reorder {policy.reorder_point} "
                      f"available {available} mean {policy.stats.mean_daily}/day")
            self._audit_event(recorder, "inventory_opt.par_recorded",
                              record.policy_id, detail)
        substitution = substitution_cover(
            shelf, component_type, blood_group, policy.stats.mean_daily,
            par_units=policy.par_level)
        return ParAssessment(record, policy, assessment, substitution)

    def _demand_units(self, component_type: ComponentType,
                      blood_group: BloodGroup, at: datetime,
                      history_days: int) -> list[int]:
        series = ReportingStore(self._store).demand_series(
            component_type, blood_group, now=at, history_days=history_days)
        return [point.units for point in series.points]

    def _shelf_by_group(self, component_type: ComponentType,
                        at: datetime) -> dict[BloodGroup, int]:
        """Unexpired available units of one component, by group."""
        rows = self._query(
            "SELECT blood_group, COUNT(*) AS units FROM component_units"
            " WHERE component_type = ? AND status = 'available'"
            " AND expires_at > ? GROUP BY blood_group",
            (component_type.value, format_datetime(at)))
        return {BloodGroup.parse(str(row["blood_group"])): int(row["units"])
                for row in rows}

    def _list(self, table: str, record_type: type[RecordT], limit: int,
              offset: int, **filters: object) -> tuple[RecordT, ...]:
        key = "policy_id" if table.endswith("policies") else "simulation_id"
        return self._page(table, filters, f"recorded_at, {key}", record_type,
                          limit=limit, offset=offset)

    def get_policy(self, policy_id: str) -> PolicyRecord:
        return self._get("inventory_opt_policies", policy_id,
                         "policy_not_found", PolicyRecord)

    def list_policies(self, *, component_type: ComponentType | None = None,
                      blood_group: BloodGroup | None = None,
                      limit: int = 100, offset: int = 0
                      ) -> tuple[PolicyRecord, ...]:
        return self._list("inventory_opt_policies", PolicyRecord, limit, offset,
                          component_type=component_type, blood_group=blood_group)

    def simulate_run(self, simulation_id: str, policy_id: str, *, at: datetime,
                     shelf_life_days: int, opening_units: int | None = None,
                     history_days: int | None = None, notes: str = "",
                     actor: str) -> SimulationAssessment:
        """Replay a recorded policy against demand history and store it.

        Opening stock and history length default to the policy
        snapshot's shelf and window, so a bare run answers "would
        this policy have coped, starting from what we held?".
        """
        with self._write(actor, at) as recorder:
            self._require_new("inventory_opt_simulations", simulation_id,
                              "duplicate_simulation")
            policy = self.get_policy(policy_id)
            history = policy.history_days if history_days is None else history_days
            opening = policy.available_units if opening_units is None else opening_units
            if policy.lead_days < 1:
                reject("a zero-lead-time policy cannot be simulated day by day",
                       "simulation_needs_lead_time")
            run = simulate_policy(
                self._demand_units(policy.component_type, policy.blood_group,
                                   at, history), opening_units=opening,
                reorder_point=policy.reorder_point, order_up_to=policy.order_up_to,
                lead_days=policy.lead_days, shelf_life_days=shelf_life_days,
                review_days=policy.review_days)
            record = cleaned_record(SimulationRecord(
                simulation_id=simulation_id, policy_id=policy_id,
                history_days=history, opening_units=opening,
                shelf_life_days=shelf_life_days, total_demand=run.total_demand,
                fulfilled_units=run.fulfilled_units, unmet_units=run.unmet_units,
                stockout_days=run.stockout_days, wastage_units=run.wastage_units,
                orders_placed=run.orders_placed, units_ordered=run.units_ordered,
                closing_units=run.closing_units, fill_rate=run.fill_rate,
                wastage_rate=run.wastage_rate,
                average_closing_units=run.average_closing_units,
                recorded_at=at, actor=recorder, notes=notes),
                simulation_id=require_identifier)
            self._insert("inventory_opt_simulations", record)
            detail = (f"policy {policy_id} demand {run.total_demand} "
                      f"unmet {run.unmet_units} wasted {run.wastage_units} "
                      f"fill {run.fill_rate}")
            self._audit_event(recorder, "inventory_opt.simulated",
                              record.simulation_id, detail)
        return SimulationAssessment(record, run, policy)

    def list_simulations(self, *, policy_id: str | None = None,
                         limit: int = 100, offset: int = 0
                         ) -> tuple[SimulationRecord, ...]:
        return self._list("inventory_opt_simulations", SimulationRecord,
                          limit, offset, policy_id=policy_id)

    def age_profiles(self, *, at: datetime,
                     component_type: ComponentType | None = None,
                     blood_group: BloodGroup | None = None
                     ) -> tuple[CellAgeProfile, ...]:
        """Age profile per shelf cell at ``at``, expired units included.

        Available-status units past expiry stay in the profile as
        the expired bucket: hiding them would flatter freshness
        exactly where it matters. Age is whole days since
        collection; shelf life is collection-to-expiry in whole
        days, rounded up so a part-day of life still counts.
        """
        require_aware(at)
        clauses = ["status = 'available'"]
        params: list[object] = []
        for column, value in (("component_type", component_type),
                              ("blood_group", blood_group)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value.value)
        rows = self._query(
            "SELECT unit_id, component_type, blood_group, collected_at, expires_at"
            f" FROM component_units WHERE {' AND '.join(clauses)}"
            " ORDER BY component_type, blood_group, collected_at, unit_id",
            tuple(params))
        cells: dict[tuple[ComponentType, BloodGroup], list[tuple[str, AgedUnit]]] = {}
        for row in rows:
            collected = stored_datetime(str(row["collected_at"]))
            expires = stored_datetime(str(row["expires_at"]))
            if collected > at:
                reject(f"unit {row['unit_id']} was collected after {at.isoformat()}",
                       "collected_in_future")
            age_days = int((at - collected).total_seconds()) // 86400
            life_seconds = int((expires - collected).total_seconds())
            shelf_days = max(1, -(-life_seconds // 86400))
            cell = (ComponentType.parse(str(row["component_type"])),
                    BloodGroup.parse(str(row["blood_group"])))
            cells.setdefault(cell, []).append(
                (str(row["unit_id"]), AgedUnit(age_days, shelf_days)))
        profiles = []
        for (component, group), units in sorted(
                cells.items(), key=lambda item: (item[0][0].value, item[0][1].value)):
            aged = [unit for _, unit in units]
            expired = tuple(unit_id for unit_id, unit in units
                            if age_bucket(unit) is AgeBucket.EXPIRED)
            oldest = max(units, key=lambda item: item[1].age_days)[0]
            profiles.append(CellAgeProfile(component, group, age_profile(aged),
                                           expired, oldest))
        return tuple(profiles)


@dataclass(frozen=True, kw_only=True)
class SimulationRecord(_Recorded):
    """One stored simulation run; rates exact text or ``None``."""

    simulation_id: str
    policy_id: str
    opening_units: int
    shelf_life_days: int
    total_demand: int
    fulfilled_units: int
    unmet_units: int
    stockout_days: int
    wastage_units: int
    orders_placed: int
    units_ordered: int
    closing_units: int
    fill_rate: Fraction | None
    wastage_rate: Fraction | None
    average_closing_units: Fraction


@dataclass(frozen=True)
class SimulationAssessment:
    """A stored run with its replay trace and policy snapshot."""

    record: SimulationRecord
    run: PolicySimulation
    policy: PolicyRecord


@dataclass(frozen=True)
class CellAgeProfile:
    """Age profile of one component/group shelf cell."""

    component_type: ComponentType
    blood_group: BloodGroup
    profile: AgeProfile
    expired_unit_ids: tuple[str, ...]
    oldest_unit_id: str | None
