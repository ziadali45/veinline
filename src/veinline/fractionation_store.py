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
from veinline.records import RecordT
from veinline.repository import Repository
from veinline.test_algorithm import InterpretationStatus
from veinline.testing import TestCode
from veinline.testing_store import TestingStore
from veinline.timeutil import format_datetime, require_aware
from veinline.validation import require_identifier, require_text


@dataclass(frozen=True)
class _PoolOutcome:
    pool: frac.FractionationPool


@dataclass(frozen=True)
class PoolOutcome(_PoolOutcome):
    """An assembled pool with the exact assessment that admitted it."""

    assessment: frac.PoolAssessment

    @property
    def shortfall_ml(self) -> int:
        return self.assessment.shortfall_ml

@dataclass(frozen=True)
class ShipmentOutcome(_PoolOutcome):
    """A shipment attempt: shipped, or held with its exact hold end."""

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


@dataclass(frozen=True)
class LookbackOutcome:
    """Pools a reactive donation implicated, with exact exposures."""

    donation_id: str
    cases: tuple[frac.LookbackCase, ...]
    exposures: tuple[frac.LookbackExposure, ...]

    @property
    def affected(self) -> bool:
        return bool(self.cases)


@dataclass(frozen=True)
class FractionationSummary:
    """The fractionation standing at one instant, exact volumes."""

    at: datetime
    pools: int
    assembled: int
    shipped: int
    quarantined: int
    recalled: int
    recovered_volume_ml: int
    source_volume_ml: int
    held_pools: int
    shortfall_pools: int
    shortfall_ml: int
    yields_recorded: int
    yields_out_of_band: int
    lookback_cases: int

    @property
    def needs_attention(self) -> bool:
        return bool(self.shortfall_pools or self.quarantined or self.recalled
                    or self.yields_out_of_band)


_POOL_CHILD_TABLES = frozenset({
    "fractionation_pool_members", "fractionation_shipments", "fractionation_yields"})


class FractionationStore(Repository):
    """Fractionation pools and everything that happens to them."""

    def _markers_negative(self, donation_id: str) -> bool:
        """Every viral marker confirmed negative; malaria too, if done."""
        panel = TestingStore(self._store).panel_status(donation_id)
        by_code = {item.test_code: item.status for item in panel.interpretations}
        required = set(frac.VIRAL_MARKERS)
        checked = required | {TestCode.MALARIA_ANTIBODY}
        return required <= by_code.keys() and all(
            by_code[code] is InterpretationStatus.CONFIRMED_NEGATIVE
            for code in checked & by_code.keys())

    def assemble_pool(self, pool_id: str, unit_ids: tuple[str, ...],
                      target_volume_ml: int, *, at: datetime, actor: str,
                      notes: str = "") -> PoolOutcome:
        """Assemble one pool from quarantined frozen plasma units.

        A shortfall does not refuse assembly: the pool is recorded
        with its exact shortfall for the caller to alert on. An
        ineligible unit refuses the whole pool, reasons itemised.
        """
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
                candidates.append(frac.PoolCandidate(unit,
                    DonationType.parse(snapshot.donation_type),
                    self._markers_negative(unit.donation_id)))
            assessment = frac.assess_pool(tuple(candidates), target_volume_ml, at)
            if not assessment.all_eligible:
                detail = "; ".join(f"{verdict.unit_id}: {', '.join(verdict.reason_codes)}"
                    for verdict in assessment.verdicts if not verdict.eligible)
                block(f"pool refused, ineligible units: {detail}", "unit_ineligible")
            pool = frac.FractionationPool(pool_id=checked_id, plasma_class=assessment.plasma_class,
                status=frac.PoolStatus.ASSEMBLED,
                target_volume_ml=target_volume_ml,
                total_volume_ml=assessment.total_volume_ml,
                unit_count=len(candidates), assembled_at=at,
                hold_until=assessment.hold_until, actor=recorder, notes=notes.strip())
            self._insert("fractionation_pools", pool)
            for candidate, verdict in zip(candidates, assessment.verdicts, strict=True):
                unit = candidate.unit
                snapshot = snapshots[unit.unit_id]
                grade = verdict.grade
                if grade is None:  # eligible verdicts always carry a grade
                    block(f"unit {unit.unit_id} has no freeze grade", "unit_ineligible")
                self._insert("fractionation_pool_members", frac.PoolMember(unit.unit_id, grade,
                    pool_id=checked_id,
                    donation_id=snapshot.donation_id, donor_id=snapshot.donor_id,
                    volume_ml=unit.volume_ml))
                unit.transition_to(ComponentStatus.POOLED)
                self._update("component_units", unit.unit_id,
                             {"status": ComponentStatus.POOLED.value, "location_id": None})
            detail = (f"{pool.plasma_class.value} {pool.total_volume_ml}ml"
                      f" of {target_volume_ml}ml target, {pool.unit_count} units,"
                      f" hold until {pool.hold_until.isoformat()}")
            if assessment.shortfall_ml:
                detail += f", shortfall {assessment.shortfall_ml}ml"
            self._audit_event(recorder, "fractionation.pool_assembled", checked_id, detail)
        return PoolOutcome(self.get_pool(checked_id), assessment)

    def get_pool(self, pool_id: str) -> frac.FractionationPool:
        return self._get("fractionation_pools", pool_id, "pool_not_found", frac.FractionationPool)

    def _pool_records(self, pool_id: str, record_type: type[RecordT],
                      table: str) -> tuple[RecordT, ...]:
        """One pool's child rows in insertion order, pool checked first."""
        if table not in _POOL_CHILD_TABLES:
            block(f"table {table!r} holds no pool child rows", "bad_pool_table")
        self.get_pool(pool_id)
        return self._query_records(record_type,
            f"SELECT * FROM {table} WHERE pool_id = ? ORDER BY rowid",
            (pool_id,))

    def members_for(self, pool_id: str) -> tuple[frac.PoolMember, ...]:
        """A pool's members in assembly order, facts snapshotted."""
        return self._pool_records(pool_id, frac.PoolMember,
                                  "fractionation_pool_members")

    def list_pools(self, *, status: frac.PoolStatus | None = None,
                   plasma_class: frac.PlasmaClass | None = None,
                   limit: int = 100, offset: int = 0,
                   ) -> tuple[frac.FractionationPool, ...]:
        return self._page("fractionation_pools", {"status": status, "plasma_class": plasma_class},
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
        if (pool := self.get_pool(pool_id)).status is not frac.PoolStatus.ASSEMBLED:
            block(f"pool {pool_id} is {pool.status.value}, not assembled", "pool_not_shippable")
        if not frac.shipment_temperature_ok(celsius):
            block(f"shipment at {celsius} C is above the -20 C frozen limit", "shipment_too_warm")
        if at < pool.hold_until:
            return ShipmentOutcome(pool, None, ("inventory_hold",))
        with self._write(actor, at=at) as recorder:
            self._require_new("fractionation_shipments", checked_id, "duplicate_shipment")
            shipment = frac.FractionationShipment(shipment_id=checked_id, pool_id=pool_id,
                fractionator=checked_fractionator, shipped_at=at,
                volume_ml=pool.total_volume_ml, celsius=celsius,
                actor=recorder, notes=notes.strip())
            self._insert("fractionation_shipments", shipment)
            self._update("fractionation_pools", pool_id, {"status": frac.PoolStatus.SHIPPED.value})
            self._audit_event(recorder, "fractionation.pool_shipped", pool_id,
                f"{pool.total_volume_ml}ml {pool.plasma_class.value} to"
                f" {checked_fractionator} at {celsius} C, shipment {checked_id}")
        return ShipmentOutcome(self.get_pool(pool_id), shipment)

    def shipment_for(self, pool_id: str) -> frac.FractionationShipment | None:
        rows = self._pool_records(pool_id, frac.FractionationShipment,
                                  "fractionation_shipments")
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
        checked_id = require_identifier(yield_id, "yield_id")
        with self._write(actor, at=at) as recorder:
            if (pool := self.get_pool(pool_id)).status is not frac.PoolStatus.SHIPPED:
                block(f"pool {pool_id} is {pool.status.value}, not shipped", "pool_not_shipped")
            self._require_new("fractionation_yields", checked_id, "duplicate_yield")
            if self._exists("SELECT 1 FROM fractionation_yields"
                    " WHERE pool_id = ? AND product = ?",
                    (pool_id, product.value)):
                block(f"{product.value} yield already recorded for pool {pool_id}",
                      "duplicate_product_yield")
            assessment = frac.assess_yield(product, pool.total_volume_ml, actual)
            record = frac.YieldRecord(yield_id=checked_id, pool_id=pool_id, product=product,
                expected=assessment.expected, actual=actual,
                recovery=assessment.recovery, standing=assessment.standing,
                recorded_at=at, actor=recorder, notes=notes.strip())
            self._insert("fractionation_yields", record)
            self._audit_event(recorder, "fractionation.yield_recorded", pool_id,
                f"{product.value} {actual}{product.unit_label} of"
                f" {assessment.expected}{product.unit_label} expected,"
                f" recovery {assessment.recovery} {assessment.standing.value}")
        return YieldOutcome(record, assessment)

    def yields_for(self, pool_id: str) -> tuple[frac.YieldRecord, ...]:
        return self._pool_records(pool_id, frac.YieldRecord, "fractionation_yields")

    def lookback(self, donation_id: str, *, at: datetime, actor: str,
                 notes: str = "") -> LookbackOutcome:
        """Implicate every pool a now-reactive donation joined.

        An assembled pool is quarantined before it can ship; a shipped
        pool is recalled from the fractionator. The whole pool is
        implicated, not just the reactive unit, because the product
        was manufactured from the mixture. Re-running lookback for the
        same donation returns the existing cases unchanged: the alarm
        is raised once, however often it is checked.
        """
        snapshot = donation_snapshot(self._store, donation_id)
        rows = self._query("SELECT DISTINCT pool_id FROM fractionation_pool_members"
            " WHERE donation_id = ? ORDER BY pool_id", (donation_id,))
        cases: list[frac.LookbackCase] = []
        exposures: list[frac.LookbackExposure] = []
        with self._write(actor, at=at) as recorder:
            for row in rows:
                pool_id = str(row["pool_id"])
                pool = self.get_pool(pool_id)
                exposure = frac.lookback_exposure(self.members_for(pool_id),
                    frozenset({donation_id}))
                exposures.append(exposure)
                case_id = f"LB-{pool_id}-{donation_id}"
                existing = self._query_records(frac.LookbackCase,
                    "SELECT * FROM fractionation_lookback_cases WHERE case_id = ?",
                    (case_id,))
                if existing:
                    cases.append(existing[0])
                    continue
                standing = { frac.PoolStatus.ASSEMBLED: frac.PoolStatus.QUARANTINED,
                    frac.PoolStatus.SHIPPED: frac.PoolStatus.RECALLED,
                }.get(pool.status, pool.status)
                if standing is not pool.status:
                    self._update("fractionation_pools", pool_id, {"status": standing.value})
                case = frac.LookbackCase(case_id=case_id, pool_id=pool_id, donation_id=donation_id,
                    donor_id=snapshot.donor_id, pool_status=standing,
                    implicated_volume_ml=exposure.implicated_volume_ml,
                    exposure_fraction=exposure.exposure_fraction,
                    opened_at=at, actor=recorder, notes=notes.strip())
                self._insert("fractionation_lookback_cases", case)
                cases.append(case)
                self._audit_event(recorder, "fractionation.lookback_opened", pool_id,
                    f"donation {donation_id} reactive; pool {standing.value},"
                    f" implicated {exposure.implicated_volume_ml}ml of"
                    f" {exposure.volume_ml}ml"
                    f" ({exposure.exposure_fraction})")
        return LookbackOutcome(donation_id, tuple(cases), tuple(exposures))

    def _grouped(self, column: str, aggregate: str) -> dict[str, int]:
        """Pool counts or volumes grouped by one allowlisted column."""
        if column not in ("status", "plasma_class"):
            block(f"cannot group pools by {column!r}", "bad_group_column")
        rows = self._query(f"SELECT {column} AS key, {aggregate} AS value"
                           f" FROM fractionation_pools GROUP BY {column}")
        return {str(row["key"]): int(row["value"]) for row in rows}

    def summary(self, at: datetime) -> FractionationSummary:
        """Pools, exact volumes by class, holds, shortfalls, yields."""
        at = require_aware(at)
        counts = self._grouped("status", "COUNT(*)")
        volumes = self._grouped("plasma_class", "COALESCE(SUM(total_volume_ml), 0)")
        held = self._count("SELECT COUNT(*) FROM fractionation_pools"
            " WHERE status = 'assembled' AND hold_until > ?",
            (format_datetime(at),))
        shortfall = self._query_one("SELECT COUNT(*) AS pools,"
            " COALESCE(SUM(target_volume_ml - total_volume_ml), 0) AS ml"
            " FROM fractionation_pools"
            " WHERE status = 'assembled' AND total_volume_ml < target_volume_ml")
        yields = self._query_one("SELECT COUNT(*) AS n,"
            " COALESCE(SUM(standing != 'in_band'), 0) AS out_of_band"
            " FROM fractionation_yields")
        return FractionationSummary(at=at, pools=sum(counts.values()),
            assembled=counts.get("assembled", 0), shipped=counts.get("shipped", 0),
            quarantined=counts.get("quarantined", 0),
            recalled=counts.get("recalled", 0),
            recovered_volume_ml=volumes.get("recovered", 0),
            source_volume_ml=volumes.get("source", 0), held_pools=held,
            shortfall_pools=int(shortfall["pools"]) if shortfall else 0,
            shortfall_ml=int(shortfall["ml"]) if shortfall else 0,
            yields_recorded=int(yields["n"]) if yields else 0,
            yields_out_of_band=int(yields["out_of_band"]) if yields else 0,
            lookback_cases=self._count("SELECT COUNT(*) FROM fractionation_lookback_cases"))
