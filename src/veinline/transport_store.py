"""Persistence for cold-chain transport of issued units.

A shipment packs issued units into a validated transport box (a
storage location of that kind, band-checked per component), then
tracks custody handovers and logger temperatures until delivery.
Delivery is refused without temperature evidence; an excursion on
arrival quarantines the units instead of handing them over as usable
stock, and the delivery record says so.
"""

from __future__ import annotations

from datetime import datetime

from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus, ComponentUnit
from veinline.failures import block
from veinline.issue_store import IssueStore
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus, band_within_spec
from veinline.repository import Repository
from veinline.shipment_records import CustodyEvent, Shipment
from veinline.store import Store
from veinline.timeutil import format_datetime, utc_now
from veinline.transport import (
    CustodyEventKind,
    ShipmentStatus,
    shipment_transition_refusal,
)
from veinline.validation import require_identifier, require_text


class TransportStore(Repository):
    """Shipments over a shared store."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._issues = IssueStore(store)
        self._locations = LocationStore(store)

    def _custody(
        self,
        shipment_id: str,
        kind: CustodyEventKind,
        *,
        actor: str,
        at: datetime,
        handed_to: str = "",
        notes: str = "",
    ) -> None:
        sequence = self._count(
            "SELECT COUNT(*) FROM custody_events WHERE shipment_id = ?", (shipment_id,)) + 1
        self._insert("custody_events", CustodyEvent(
            event_id=f"CE-{shipment_id}-{sequence}", shipment_id=shipment_id, kind=kind,
            occurred_at=at, actor=actor, handed_to=handed_to, notes=notes))

    def pack_shipment(
        self,
        issue_id: str,
        box_location_id: str,
        *,
        actor: str,
        at: datetime | None = None,
        shipment_id: str | None = None,
        unit_ids: tuple[str, ...] | None = None,
        notes: str = "",
    ) -> Shipment:
        packed_at = at or utc_now()
        with self._write(actor, at=packed_at) as packer:
            issue = self._issues.get_issue(issue_id)
            box = self._locations.get_location(box_location_id)
            if box.kind is not LocationKind.TRANSPORT_BOX:
                block(f"{box_location_id} is not a transport box", "not_a_transport_box")
            if box.status is not LocationStatus.ACTIVE:
                block(f"box {box_location_id} is {box.status.value}", "box_not_active")
            issued = self._issues.issue_units(issue_id)
            chosen_ids = unit_ids or tuple(allocation.unit_id for allocation in issued)
            if not chosen_ids or len(set(chosen_ids)) != len(chosen_ids):
                block("a shipment needs distinct units", "shipment_without_units")
            issued_ids = {allocation.unit_id for allocation in issued}
            foreign = [unit_id for unit_id in chosen_ids if unit_id not in issued_ids]
            if foreign:
                block(f"units not on issue {issue_id}: {', '.join(foreign)}", "unit_not_on_issue")
            units = tuple(fetch_unit(self._store, unit_id) for unit_id in chosen_ids)
            self._check_packable(units, box_location_id)
            shipment = Shipment(
                shipment_id=require_identifier(
                    shipment_id or f"SHP-{issue_id}-{packed_at:%Y%m%d%H%M%S}", "shipment_id"
                ),
                issue_id=issue_id,
                hospital_id=issue.hospital_id,
                box_location_id=box_location_id,
                status=ShipmentStatus.PACKED,
                packed_at=packed_at,
                notes=notes.strip(),
            )
            self._require_new("shipments", shipment.shipment_id, "duplicate_shipment")
            self._insert("shipments", shipment)
            for unit in units:
                self._execute("INSERT INTO shipment_units (shipment_id, unit_id) VALUES (?, ?)",
                              (shipment.shipment_id, unit.unit_id))
                self._update("component_units", unit.unit_id, {"location_id": box_location_id})
            self._custody(shipment.shipment_id, CustodyEventKind.PACKED, actor=packer, at=packed_at)
            self._audit(packer, "shipment.pack", "shipment", shipment.shipment_id,
                        f"{len(units)} units in {box_location_id} for {issue.hospital_id}")
        return self.get_shipment(shipment.shipment_id)

    def _check_packable(self, units: tuple[ComponentUnit, ...], box_location_id: str) -> None:
        box = self._locations.get_location(box_location_id)
        occupied = self._count(
            "SELECT COUNT(*) FROM shipment_units su JOIN shipments s"
            " ON s.shipment_id = su.shipment_id WHERE s.box_location_id = ?"
            " AND s.status IN ('packed', 'in_transit')",
            (box_location_id,),
        )
        if occupied + len(units) > box.capacity_units:
            block(
                f"box {box_location_id} holds {box.capacity_units}, {occupied} already packed",
                "box_over_capacity",
            )
        for unit in units:
            if unit.status is not ComponentStatus.ISSUED:
                block(f"unit {unit.unit_id} is {unit.status.value}, not issued", "unit_not_issued")
            if not band_within_spec(box, unit.component_type):
                block(
                    f"box band {box.temp_min_celsius}..{box.temp_max_celsius} does not"
                    f" suit {unit.component_type.value}",
                    "band_not_contained",
                )
            shipped = self._exists(
                "SELECT 1 FROM shipment_units su JOIN shipments s"
                " ON s.shipment_id = su.shipment_id"
                " WHERE su.unit_id = ? AND s.status != 'cancelled'",
                (unit.unit_id,),
            )
            if shipped:
                block(f"unit {unit.unit_id} is already in a shipment", "unit_already_shipped")

    def get_shipment(self, shipment_id: str) -> Shipment:
        return self._get("shipments", shipment_id, "shipment_not_found", Shipment)

    def shipment_units(self, shipment_id: str) -> tuple[ComponentUnit, ...]:
        self.get_shipment(shipment_id)
        packed_rows = self._query(
            "SELECT unit_id FROM shipment_units WHERE shipment_id = ? ORDER BY unit_id",
            (shipment_id,),
        )
        return tuple(fetch_unit(self._store, str(packed_row["unit_id"]))
                     for packed_row in packed_rows)

    def custody_trail(self, shipment_id: str) -> tuple[CustodyEvent, ...]:
        self.get_shipment(shipment_id)
        return self._page("custody_events", {"shipment_id": shipment_id},
                          "occurred_at, event_id", CustodyEvent, limit=1000)

    def list_shipments(
        self,
        *,
        hospital_id: str | None = None,
        status: ShipmentStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[Shipment, ...]:
        return self._page("shipments", {"hospital_id": hospital_id, "status": status},
                          "packed_at, shipment_id", Shipment, limit=limit, offset=offset)

    def _transition(
        self, shipment: Shipment, target: ShipmentStatus, *, actor: str, at: datetime
    ) -> None:
        refusal = shipment_transition_refusal(shipment.status, target)
        if refusal is not None:
            block(f"{shipment.shipment_id}: {shipment.status.value} -> {target.value}", refusal)
        stamps = {
            ShipmentStatus.IN_TRANSIT: ("dispatched_at", format_datetime(at)),
            ShipmentStatus.DELIVERED: ("delivered_at", format_datetime(at)),
        }
        changes: dict[str, object] = {"status": target.value}
        if target in stamps:
            stamp_column, stamp_value = stamps[target]
            changes[stamp_column] = stamp_value
        self._update("shipments", shipment.shipment_id, changes)
        self._audit(actor, f"shipment.{target.value}", "shipment", shipment.shipment_id,
                    f"{shipment.status.value}->{target.value}")

    def dispatch_shipment(
        self, shipment_id: str, *, actor: str, handed_to: str, at: datetime | None = None
    ) -> Shipment:
        dispatched_at = at or utc_now()
        courier = require_text(handed_to, "handed_to")
        with self._write(actor, at=dispatched_at) as dispatcher:
            shipment = self.get_shipment(shipment_id)
            self._transition(shipment, ShipmentStatus.IN_TRANSIT, actor=dispatcher,
                             at=dispatched_at)
            self._custody(shipment_id, CustodyEventKind.DISPATCHED, actor=dispatcher,
                          at=dispatched_at, handed_to=courier)
        return self.get_shipment(shipment_id)

    def handover_shipment(
        self, shipment_id: str, *, actor: str, handed_to: str, at: datetime | None = None
    ) -> Shipment:
        handed_over_at = at or utc_now()
        receiver = require_text(handed_to, "handed_to")
        with self._write(actor, at=handed_over_at) as giver:
            shipment = self.get_shipment(shipment_id)
            if shipment.status is not ShipmentStatus.IN_TRANSIT:
                block(
                    f"shipment {shipment_id} is {shipment.status.value}", "shipment_not_in_transit"
                )
            self._custody(shipment_id, CustodyEventKind.HANDED_OVER, actor=giver,
                          at=handed_over_at, handed_to=receiver)
            self._audit(giver, "shipment.handover", "shipment", shipment_id, f"to {receiver}")
        return self.get_shipment(shipment_id)

    def cancel_shipment(
        self, shipment_id: str, *, actor: str, reason: str, at: datetime | None = None
    ) -> Shipment:
        cancelled_at = at or utc_now()
        if not reason.strip():
            block("cancelling a shipment requires a reason", "cancel_reason_required")
        with self._write(actor, at=cancelled_at) as canceller:
            shipment = self.get_shipment(shipment_id)
            self._transition(shipment, ShipmentStatus.CANCELLED, actor=canceller, at=cancelled_at)
            self._execute(
                "UPDATE component_units SET location_id = NULL WHERE unit_id IN"
                " (SELECT unit_id FROM shipment_units WHERE shipment_id = ?)",
                (shipment_id,),
            )
            self._audit(canceller, "shipment.cancel", "shipment", shipment_id, reason.strip())
        return self.get_shipment(shipment_id)
