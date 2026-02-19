"""Persistence for fractionation pools, shipments, yields, lookback.

Every write is one audited transaction. Assembling a pool consumes its
units (quarantined plasma becomes pooled material) and snapshots each
member's donation, donor, volume, and freeze grade for later lookback.
The viral-marker verdict is read from the testing area's own panel
interpretation; this store never re-judges a result.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline import fractionation as frac
from veinline.component_store import ComponentStore
from veinline.components import ComponentStatus
from veinline.donation_rows import donation_snapshot
from veinline.donations import DonationType
from veinline.failures import block
from veinline.repository import Repository
from veinline.test_algorithm import InterpretationStatus
from veinline.testing import TestCode
from veinline.testing_store import TestingStore
from veinline.timeutil import require_aware
from veinline.validation import require_identifier, require_text


@dataclass(frozen=True)
class PoolOutcome:

    pool: frac.FractionationPool
    assessment: frac.PoolAssessment

    @property
    def shortfall_ml(self) -> int:
        return self.assessment.shortfall_ml

    def held_at(self, at: datetime) -> bool:
        return self.assessment.held_at(at)



@dataclass(frozen=True)
class ShipmentOutcome:
    """A shipment attempt: shipped, or held with its exact hold end."""

    pool: frac.FractionationPool
    shipment: frac.FractionationShipment | None
    reason_codes: tuple[str, ...] = ()

    @property
    def shipped(self) -> bool:
        return self.shipment is not None


@dataclass(frozen=True)
class YieldOutcome:
    """A recorded yield with the exact assessment that judged it."""

    record: frac.YieldRecord
    assessment: frac.YieldAssessment


class FractionationStore(Repository):
    """Fractionation pools and everything that happens to them."""

    def _markers_negative(self, donation_id: str) -> bool:
        """Every viral marker confirmed negative; malaria too, if done."""
        panel = TestingStore(self._store).panel_status(donation_id)
        by_code = {item.test_code: item.status for item in panel.interpretations}
        codes = (*frac.VIRAL_MARKERS, TestCode.MALARIA_ANTIBODY)
        return all(by_code.get(code) is InterpretationStatus.CONFIRMED_NEGATIVE
                   for code in codes if code in by_code) and all(
                       code in by_code for code in frac.VIRAL_MARKERS)

    def assemble_pool(self, pool_id: str, unit_ids: tuple[str, ...],
                      target_volume_ml: int, *, at: datetime, actor: str,
                      notes: str = "") -> PoolOutcome:
        """Assemble one pool from quarantined frozen plasma units.

        A shortfall does not refuse assembly: the pool is recorded
        with its exact shortfall for the caller to alert on. An
        ineligible unit refuses the whole pool, reasons itemised.
        """
        require_aware(at)
        checked_id = require_identifier(pool_id, "pool_id")
        with self._write(actor, at=at) as recorder:
            self._require_new("fractionation_pools", checked_id, "duplicate_pool")
            components = ComponentStore(self._store)
            candidates = []
            snapshots = {}
            for unit_id in unit_ids:
                unit = components.get_unit(unit_id)
                if unit.donation_id is None:
                    block(f"unit {unit_id} has no donation to classify or trace",
                          "unit_without_donation")
                snapshot = donation_snapshot(self._store, unit.donation_id)
                snapshots[unit.unit_id] = snapshot
                candidates.append(frac.PoolCandidate(
                    unit, frac.classify(DonationType.parse(snapshot.donation_type)),
                    self._markers_negative(unit.donation_id)))
            assessment = frac.assess_pool(tuple(candidates), target_volume_ml, at)
            if not assessment.eligible:
                detail = "; ".join(
                    f"{verdict.unit_id}: {', '.join(verdict.reason_codes)}"
                    for verdict in assessment.verdicts if not verdict.eligible)
                block(f"pool refused, ineligible units: {detail}", "unit_ineligible")
            pool = frac.FractionationPool(
                pool_id=checked_id, plasma_class=assessment.plasma_class,
                status=frac.PoolStatus.ASSEMBLED,
                target_volume_ml=target_volume_ml,
                total_volume_ml=assessment.total_volume_ml,
                unit_count=len(candidates), assembled_at=at,
                hold_until=assessment.hold_until, actor=recorder,
                notes=notes.strip())
            self._insert("fractionation_pools", pool)
            for candidate, verdict in zip(candidates, assessment.verdicts, strict=True):
                unit = candidate.unit
                snapshot = snapshots[unit.unit_id]
                grade = verdict.grade
                if grade is None:  # eligible verdicts always carry a grade
                    block(f"unit {unit.unit_id} has no freeze grade", "unit_ineligible")
                self._insert("fractionation_pool_members", frac.PoolMember(
                    checked_id, unit.unit_id, snapshot.donation_id,
                    snapshot.donor_id, unit.volume_ml, grade))
                unit.transition_to(ComponentStatus.POOLED)
                self._update("component_units", unit.unit_id,
                             {"status": ComponentStatus.POOLED.value,
                              "location_id": None})
            detail = (f"{pool.plasma_class.value} {pool.total_volume_ml}ml"
                      f" of {target_volume_ml}ml target, {pool.unit_count} units,"
                      f" hold until {pool.hold_until.isoformat()}")
            if assessment.shortfall_ml:
                detail += f", shortfall {assessment.shortfall_ml}ml"
            self._audit_event(recorder, "fractionation.pool_assembled",
                              checked_id, detail)
        return PoolOutcome(self.get_pool(checked_id), assessment)

    def get_pool(self, pool_id: str) -> frac.FractionationPool:
        return self._get("fractionation_pools", pool_id, "pool_not_found",
                         frac.FractionationPool)

    def members_for(self, pool_id: str) -> tuple[frac.PoolMember, ...]:
        """A pool's members in assembly order, facts snapshotted."""
        self.get_pool(pool_id)
        return self._query_records(
            frac.PoolMember,
            "SELECT * FROM fractionation_pool_members WHERE pool_id = ?"
            " ORDER BY rowid", (pool_id,))

    def list_pools(self, *, status: frac.PoolStatus | None = None,
                   plasma_class: frac.PlasmaClass | None = None,
                   limit: int = 100, offset: int = 0,
                   ) -> tuple[frac.FractionationPool, ...]:
        return self._page("fractionation_pools",
                          {"status": status, "plasma_class": plasma_class},
                          "assembled_at, pool_id", frac.FractionationPool,
                          limit=limit, offset=offset)

    def ship_pool(self, shipment_id: str, pool_id: str, fractionator: str, *,
                  celsius: Fraction, at: datetime, actor: str,
                  notes: str = "") -> ShipmentOutcome:
        """Ship one assembled pool frozen to its fractionator.

        Before the inventory hold ends the pool does not ship and
        nothing is written: the outcome carries the hold end so the
        caller can alert with the exact date, and the same shipment
        id may be retried once the hold lifts. A warm shipment (above
        -20 C) is refused outright, hold or no hold, because plasma
        that thawed in transit is not fractionation plasma any more.
        """
        require_aware(at)
        checked_id = require_identifier(shipment_id, "shipment_id")
        checked_fractionator = require_text(fractionator, "fractionator")
        pool = self.get_pool(pool_id)
        if pool.status is not frac.PoolStatus.ASSEMBLED:
            block(f"pool {pool_id} is {pool.status.value}, not assembled",
                  "pool_not_shippable")
        if not frac.shipment_temperature_ok(celsius):
            block(f"shipment at {celsius} C is above the -20 C frozen limit",
                  "shipment_too_warm")
        if at < pool.hold_until:
            return ShipmentOutcome(pool, None, ("inventory_hold",))
        with self._write(actor, at=at) as recorder:
            self._require_new("fractionation_shipments", checked_id,
                              "duplicate_shipment")
            shipment = frac.FractionationShipment(
                shipment_id=checked_id, pool_id=pool_id,
                fractionator=checked_fractionator, shipped_at=at,
                volume_ml=pool.total_volume_ml, celsius=celsius,
                actor=recorder, notes=notes.strip())
            self._insert("fractionation_shipments", shipment)
            self._update("fractionation_pools", pool_id,
                         {"status": frac.PoolStatus.SHIPPED.value})
            self._audit_event(
                recorder, "fractionation.pool_shipped", pool_id,
                f"{pool.total_volume_ml}ml {pool.plasma_class.value} to"
                f" {checked_fractionator} at {celsius} C, shipment {checked_id}")
        return ShipmentOutcome(self.get_pool(pool_id), shipment)

    def shipment_for(self, pool_id: str) -> frac.FractionationShipment | None:
        self.get_pool(pool_id)
        rows = self._query_records(
            frac.FractionationShipment,
            "SELECT * FROM fractionation_shipments WHERE pool_id = ?", (pool_id,))
        return rows[0] if rows else None

    def record_yield(self, yield_id: str, pool_id: str, product: frac.ProductKind,
                     actual: Fraction, *, at: datetime, actor: str,
                     notes: str = "") -> YieldOutcome:
        """Record one product yield a fractionator reported for a pool.

        Only a shipped pool can yield product, and each product is
        reported once per pool: a second report for the same product
        would double-count one manufacturing run. An out-of-band
        recovery is recorded with its standing, not refused -- it is
        the evidence the pool or the process drifted.
        """
        require_aware(at)
        checked_id = require_identifier(yield_id, "yield_id")
        with self._write(actor, at=at) as recorder:
            pool = self.get_pool(pool_id)
            if pool.status is not frac.PoolStatus.SHIPPED:
                block(f"pool {pool_id} is {pool.status.value}, not shipped",
                      "pool_not_shipped")
            self._require_new("fractionation_yields", checked_id, "duplicate_yield")
            if self._exists(
                    "SELECT 1 FROM fractionation_yields"
                    " WHERE pool_id = ? AND product = ?",
                    (pool_id, product.value)):
                block(f"{product.value} yield already recorded for pool {pool_id}",
                      "duplicate_product_yield")
            assessment = frac.assess_yield(product, pool.total_volume_ml, actual)
            record = frac.YieldRecord(
                yield_id=checked_id, pool_id=pool_id, product=product,
                expected=assessment.expected, actual=actual,
                recovery=assessment.recovery, standing=assessment.standing,
                recorded_at=at, actor=recorder, notes=notes.strip())
            self._insert("fractionation_yields", record)
            self._audit_event(
                recorder, "fractionation.yield_recorded", pool_id,
                f"{product.value} {actual}{product.unit_label} of"
                f" {assessment.expected}{product.unit_label} expected,"
                f" recovery {assessment.recovery} {assessment.standing.value}")
        return YieldOutcome(record, assessment)

    def yields_for(self, pool_id: str) -> tuple[frac.YieldRecord, ...]:
        self.get_pool(pool_id)
        return self._query_records(
            frac.YieldRecord,
            "SELECT * FROM fractionation_yields WHERE pool_id = ? ORDER BY rowid",
            (pool_id,))
