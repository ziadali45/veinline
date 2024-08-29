"""Shipment, custody, and delivery record shapes.

Field order mirrors the schema columns so records render to storage
and read back through the shared record helpers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.transport import CustodyEventKind, ShipmentStatus, TransportAssessment


@dataclass(frozen=True)
class Shipment:
    shipment_id: str
    issue_id: str
    hospital_id: str
    box_location_id: str
    status: ShipmentStatus
    packed_at: datetime
    dispatched_at: datetime | None = None
    delivered_at: datetime | None = None
    received_by: str = ""
    notes: str = ""


@dataclass(frozen=True)
class CustodyEvent:
    event_id: str
    shipment_id: str
    kind: CustodyEventKind
    occurred_at: datetime
    actor: str
    handed_to: str = ""
    notes: str = ""


@dataclass(frozen=True)
class DeliveryOutcome:
    shipment: Shipment
    assessments: tuple[TransportAssessment, ...]
    quarantined_unit_ids: tuple[str, ...]

    @property
    def excursion(self) -> bool:
        return any(assessment.excursion for assessment in self.assessments)
