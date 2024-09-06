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
from veinline.repository import (
    Repository,
    chosen,
    get_record,
    insert_record,
    page_records,
    require_new,
)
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
        count = self._store.scalar(
            "SELECT COUNT(*) FROM custody_events WHERE shipment_id = ?", (shipment_id,)
        )
        sequence = int(count) + 1 if isinstance(count, int) else 1
        insert_record(
            self._store,
            "custody_events",
            CustodyEvent(
                event_id=f"CE-{shipment_id}-{sequence}",
                shipment_id=shipment_id,
                kind=kind,
                occurred_at=at,
                actor=actor,
                handed_to=handed_to,
                notes=notes,
            ),
        )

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
        moment = at or utc_now()
        with self._write(actor, at=moment) as packer:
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
                    shipment_id or f"SHP-{issue_id}-{moment:%Y%m%d%H%M%S}", "shipment_id"
                ),
                issue_id=issue_id,
                hospital_id=issue.hospital_id,
                box_location_id=box_location_id,
                status=ShipmentStatus.PACKED,
                packed_at=moment,
                notes=notes.strip(),
            )
            require_new(self._store, "shipments", shipment.shipment_id, "duplicate_shipment")
            insert_record(self._store, "shipments", shipment)
            for unit in units:
                self._store.execute(
                    "INSERT INTO shipment_units (shipment_id, unit_id) VALUES (?, ?)",
                    (shipment.shipment_id, unit.unit_id),
                )
                self._store.execute(
                    "UPDATE component_units SET location_id = ? WHERE unit_id = ?",
                    (box_location_id, unit.unit_id),
                )
            self._custody(shipment.shipment_id, CustodyEventKind.PACKED, actor=packer, at=moment)
            self._audit(
                packer,
                "shipment.pack",
                "shipment",
                shipment.shipment_id,
                f"{len(units)} units in {box_location_id} for {issue.hospital_id}",
            )
        return self.get_shipment(shipment.shipment_id)

    def _check_packable(self, units: tuple[ComponentUnit, ...], box_location_id: str) -> None:
        box = self._locations.get_location(box_location_id)
        already = self._store.scalar(
            "SELECT COUNT(*) FROM shipment_units su JOIN shipments s"
            " ON s.shipment_id = su.shipment_id WHERE s.box_location_id = ?"
            " AND s.status IN ('packed', 'in_transit')",
            (box_location_id,),
        )
        occupied = int(already) if isinstance(already, int) else 0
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
            shipped = self._store.exists(
                "SELECT 1 FROM shipment_units su JOIN shipments s"
                " ON s.shipment_id = su.shipment_id"
                " WHERE su.unit_id = ? AND s.status != 'cancelled'",
                (unit.unit_id,),
            )
            if shipped:
                block(f"unit {unit.unit_id} is already in a shipment", "unit_already_shipped")

    def get_shipment(self, shipment_id: str) -> Shipment:
        return get_record(self._store, "shipments", shipment_id, "shipment_not_found", Shipment)

    def shipment_units(self, shipment_id: str) -> tuple[ComponentUnit, ...]:
        self.get_shipment(shipment_id)
        rows = self._store.query(
            "SELECT unit_id FROM shipment_units WHERE shipment_id = ? ORDER BY unit_id",
            (shipment_id,),
        )
        return tuple(fetch_unit(self._store, str(row["unit_id"])) for row in rows)

    def custody_trail(self, shipment_id: str) -> tuple[CustodyEvent, ...]:
        self.get_shipment(shipment_id)
        return page_records(
            self._store,
            "custody_events",
            [("shipment_id = ?", shipment_id)],
            "occurred_at, event_id",
            (1000, 0),
            record_type=CustodyEvent,
        )

    def list_shipments(
        self,
        *,
        hospital_id: str | None = None,
        status: ShipmentStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[Shipment, ...]:
        candidates: list[tuple[str, object]] = [
            ("hospital_id = ?", hospital_id),
            ("status = ?", status.value if status else None),
        ]
        return page_records(
            self._store,
            "shipments",
            chosen(candidates),
            "packed_at, shipment_id",
            (limit, offset),
            record_type=Shipment,
        )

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
        if target in stamps:
            column, value = stamps[target]
            self._store.execute(
                f"UPDATE shipments SET status = ?, {column} = ? WHERE shipment_id = ?",
                (target.value, value, shipment.shipment_id),
            )
        else:
            self._store.execute(
                "UPDATE shipments SET status = ? WHERE shipment_id = ?",
                (target.value, shipment.shipment_id),
            )
        self._audit(
            actor,
            f"shipment.{target.value}",
            "shipment",
            shipment.shipment_id,
            f"{shipment.status.value}->{target.value}",
        )

    def dispatch_shipment(
        self, shipment_id: str, *, actor: str, handed_to: str, at: datetime | None = None
    ) -> Shipment:
        moment = at or utc_now()
        courier = require_text(handed_to, "handed_to")
        with self._write(actor, at=moment) as dispatcher:
            shipment = self.get_shipment(shipment_id)
            self._transition(shipment, ShipmentStatus.IN_TRANSIT, actor=dispatcher, at=moment)
            self._custody(
                shipment_id,
                CustodyEventKind.DISPATCHED,
                actor=dispatcher,
                at=moment,
                handed_to=courier,
            )
        return self.get_shipment(shipment_id)

    def handover_shipment(
        self, shipment_id: str, *, actor: str, handed_to: str, at: datetime | None = None
    ) -> Shipment:
        moment = at or utc_now()
        receiver = require_text(handed_to, "handed_to")
        with self._write(actor, at=moment) as giver:
            shipment = self.get_shipment(shipment_id)
            if shipment.status is not ShipmentStatus.IN_TRANSIT:
                block(
                    f"shipment {shipment_id} is {shipment.status.value}", "shipment_not_in_transit"
                )
            self._custody(
                shipment_id,
                CustodyEventKind.HANDED_OVER,
                actor=giver,
                at=moment,
                handed_to=receiver,
            )
            self._audit(giver, "shipment.handover", "shipment", shipment_id, f"to {receiver}")
        return self.get_shipment(shipment_id)

    def cancel_shipment(
        self, shipment_id: str, *, actor: str, reason: str, at: datetime | None = None
    ) -> Shipment:
        moment = at or utc_now()
        if not reason.strip():
            block("cancelling a shipment requires a reason", "cancel_reason_required")
        with self._write(actor, at=moment) as canceller:
            shipment = self.get_shipment(shipment_id)
            self._transition(shipment, ShipmentStatus.CANCELLED, actor=canceller, at=moment)
            self._store.execute(
                "UPDATE component_units SET location_id = NULL WHERE unit_id IN"
                " (SELECT unit_id FROM shipment_units WHERE shipment_id = ?)",
                (shipment_id,),
            )
            self._audit(canceller, "shipment.cancel", "shipment", shipment_id, reason.strip())
        return self.get_shipment(shipment_id)
