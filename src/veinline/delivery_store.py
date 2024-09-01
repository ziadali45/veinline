"""Cold-chain evidence and delivery confirmation for shipments.

Delivery is refused without temperature logging: a box that arrives
with no logger trace cannot be shown to have stayed in band. An
excursion on arrival quarantines the units for assessment instead of
handing them over as usable, and the outcome reports it as a partial
answer. When the last issued unit of an order is delivered, the
order completes.
"""

from __future__ import annotations

from datetime import datetime

from veinline.failures import block
from veinline.orders import OrderStatus
from veinline.shipment_records import DeliveryOutcome, Shipment
from veinline.timeutil import format_datetime, stored_datetime, utc_now
from veinline.transport import (
    CustodyEventKind,
    ShipmentStatus,
    TemperatureObservation,
    TransportAssessment,
    assess_transport,
)
from veinline.transport_store import TransportStore
from veinline.validation import require_text


class DeliveryStore(TransportStore):
    """Temperature logging and delivery over the shipment store."""

    def record_temperature(
        self,
        shipment_id: str,
        *,
        observed_at: datetime,
        celsius: float,
        actor: str,
    ) -> TemperatureObservation:
        observation = TemperatureObservation(observed_at=observed_at, celsius=celsius)
        with self._write(actor, at=observed_at) as logger:
            shipment = self.get_shipment(shipment_id)
            if shipment.status is ShipmentStatus.CANCELLED:
                block(f"shipment {shipment_id} is cancelled", "shipment_cancelled")
            duplicate = self._store.exists(
                "SELECT 1 FROM shipment_temperatures WHERE shipment_id = ? AND observed_at = ?",
                (shipment_id, format_datetime(observed_at)),
            )
            if duplicate:
                block(
                    f"a reading already exists at {format_datetime(observed_at)}",
                    "duplicate_temperature_observation",
                )
            count = self._store.scalar(
                "SELECT COUNT(*) FROM shipment_temperatures WHERE shipment_id = ?",
                (shipment_id,),
            )
            sequence = int(count) + 1 if isinstance(count, int) else 1
            self._store.execute(
                "INSERT INTO shipment_temperatures"
                " (reading_id, shipment_id, observed_at, celsius, actor)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    f"ST-{shipment_id}-{sequence}",
                    shipment_id,
                    format_datetime(observed_at),
                    celsius,
                    logger,
                ),
            )
            self._audit(
                logger,
                "shipment.temperature",
                "shipment",
                shipment_id,
                f"{celsius} C at {format_datetime(observed_at)}",
            )
        return observation

    def temperatures(self, shipment_id: str) -> tuple[TemperatureObservation, ...]:
        self.get_shipment(shipment_id)
        rows = self._store.query(
            "SELECT observed_at, celsius FROM shipment_temperatures"
            " WHERE shipment_id = ? ORDER BY observed_at",
            (shipment_id,),
        )
        return tuple(
            TemperatureObservation(
                observed_at=stored_datetime(str(row["observed_at"])),
                celsius=float(str(row["celsius"])),
            )
            for row in rows
        )

    def assess_shipment(self, shipment_id: str) -> tuple[TransportAssessment, ...]:
        observations = self.temperatures(shipment_id)
        components = sorted(
            {unit.component_type for unit in self.shipment_units(shipment_id)},
            key=lambda component: component.value,
        )
        return tuple(assess_transport(component, observations) for component in components)

    def deliver_shipment(
        self,
        shipment_id: str,
        *,
        actor: str,
        received_by: str,
        at: datetime | None = None,
    ) -> DeliveryOutcome:
        moment = at or utc_now()
        receiver = require_text(received_by, "received_by")
        with self._write(actor, at=moment) as deliverer:
            shipment = self.get_shipment(shipment_id)
            assessments = self.assess_shipment(shipment_id)
            if not self.temperatures(shipment_id):
                block(
                    "delivery requires temperature logging evidence",
                    "temperature_not_recorded",
                )
            self._transition(shipment, ShipmentStatus.DELIVERED, actor=deliverer, at=moment)
            self._store.execute(
                "UPDATE shipments SET received_by = ? WHERE shipment_id = ?",
                (receiver, shipment_id),
            )
            self._custody(
                shipment_id,
                CustodyEventKind.DELIVERED,
                actor=deliverer,
                at=moment,
                handed_to=receiver,
            )
            quarantined: tuple[str, ...] = ()
            if any(assessment.excursion for assessment in assessments):
                units = self.shipment_units(shipment_id)
                quarantined = tuple(unit.unit_id for unit in units)
                for unit in units:
                    self._store.execute(
                        "UPDATE component_units SET status = 'return_quarantine',"
                        " location_id = NULL WHERE unit_id = ? AND status = 'issued'",
                        (unit.unit_id,),
                    )
                worst = max(a.worst_deviation_celsius for a in assessments)
                self._audit(
                    deliverer,
                    "shipment.excursion",
                    "shipment",
                    shipment_id,
                    f"excursion on arrival, worst deviation {worst} C;"
                    f" {len(quarantined)} units quarantined",
                )
            self._complete_order_if_delivered(shipment, actor=deliverer)
        return DeliveryOutcome(
            shipment=self.get_shipment(shipment_id),
            assessments=assessments,
            quarantined_unit_ids=quarantined,
        )

    def _complete_order_if_delivered(self, shipment: Shipment, *, actor: str) -> None:
        issue = self._issues.get_issue(shipment.issue_id)
        row = self._store.query_one(
            "SELECT (SELECT COUNT(*) FROM issue_units iu JOIN issues i"
            " ON i.issue_id = iu.issue_id WHERE i.order_id = ?) AS issued_units,"
            " (SELECT COUNT(DISTINCT su.unit_id) FROM shipment_units su"
            " JOIN shipments s ON s.shipment_id = su.shipment_id"
            " JOIN issues i ON i.issue_id = s.issue_id"
            " WHERE i.order_id = ? AND s.status = 'delivered') AS delivered_units,"
            " (SELECT status FROM hospital_orders WHERE order_id = ?) AS order_status",
            (issue.order_id, issue.order_id, issue.order_id),
        )
        if row is None:
            return
        if (
            int(row["issued_units"]) > 0
            and int(row["issued_units"]) == int(row["delivered_units"])
            and str(row["order_status"]) == OrderStatus.ISSUED.value
        ):
            self._store.execute(
                "UPDATE hospital_orders SET status = 'completed' WHERE order_id = ?",
                (issue.order_id,),
            )
            self._audit(
                actor, "order.completed", "hospital_order", issue.order_id, "all units delivered"
            )
