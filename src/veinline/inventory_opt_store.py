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
from veinline.inventory_opt import (
    ParLevel,
    StockAssessment,
    SubstitutionCover,
    assess_stock,
    par_level,
    substitution_cover,
)
from veinline.reporting_store import ReportingStore
from veinline.repository import Repository
from veinline.timeutil import format_datetime
from veinline.validation import cleaned_record, require_identifier

DEFAULT_HISTORY_DAYS, DEFAULT_LEAD_DAYS, DEFAULT_REVIEW_DAYS = 28, 2, 7
DEFAULT_SERVICE_LEVEL = Fraction(95, 100)


@dataclass(frozen=True)
class PolicyRecord:
    """One recorded par policy; fractions stored as exact text."""

    policy_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    lead_days: int
    review_days: int
    history_days: int
    service_level: Fraction
    mean_daily: Fraction
    variance_daily: Fraction
    safety_stock: int
    reorder_point: int
    order_up_to: int
    available_units: int
    below_par: bool
    recorded_at: datetime
    actor: str
    notes: str = ""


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
            series = ReportingStore(self._store).demand_series(
                component_type, blood_group, now=at, history_days=history_days)
            policy = par_level([point.units for point in series.points],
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

    def get_policy(self, policy_id: str) -> PolicyRecord:
        return self._get("inventory_opt_policies", policy_id,
                         "policy_not_found", PolicyRecord)

    def list_policies(self, *, component_type: ComponentType | None = None,
                      blood_group: BloodGroup | None = None,
                      limit: int = 100, offset: int = 0
                      ) -> tuple[PolicyRecord, ...]:
        filters: dict[str, object] = {"component_type": component_type,
                                      "blood_group": blood_group}
        return self._page("inventory_opt_policies", filters,
                          "recorded_at, policy_id", PolicyRecord,
                          limit=limit, offset=offset)
