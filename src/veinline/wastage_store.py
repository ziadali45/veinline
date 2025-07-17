"""Persistence for wastage events, summaries, Pareto, expiry risk.

Recording an event is the managed path for losing a unit: a live
unit is moved to discarded (or expired, for an expiry loss at or
after its expiry) in the same transaction as the event and audit
rows, so stock and wastage history can never disagree. A unit
already discarded or expired through the older paths may still
gain its event afterwards -- that backfill is how historical
losses enter root-cause analysis -- but a unit that was issued,
pooled, or split was not wasted here and is refused.

Summary rates resolve wasted events against issued units in the
same period. Site attribution for an issued unit is its last
recorded placement before issue (issue clears the shelf location);
units never placed, and wastage with no site, fall under
``(unplaced)`` rather than vanishing from the site breakdown.
"""

from __future__ import annotations

from datetime import datetime

from veinline.blood import ComponentType
from veinline.component_records import ComponentRepository
from veinline.components import ComponentStatus, ComponentUnit, DiscardReason
from veinline.failures import block
from veinline.records import from_row
from veinline.wastage import (
    DEFAULT_UNIT_COST_MINOR,
    WastageEvent,
    WastageReason,
    validate_wastage_event,
)

UNPLACED_SITE = "(unplaced)"

# Wastage reason to the unit discard reason the older lifecycle
# records, so a managed loss reads the same in unit history.
_DISCARD_REASONS: dict[WastageReason, DiscardReason] = {
    WastageReason.EXPIRED: DiscardReason.EXPIRED,
    WastageReason.OUTDATED_STOCK: DiscardReason.QUALITY_FAILURE,
    WastageReason.TEMPERATURE_EXCURSION: DiscardReason.TEMPERATURE_EXCURSION,
    WastageReason.TRANSPORT_FAILURE: DiscardReason.TEMPERATURE_EXCURSION,
    WastageReason.BROKEN: DiscardReason.BAG_DAMAGE,
    WastageReason.CLINICAL_DISCARD: DiscardReason.OTHER,
    WastageReason.REACTIVE_TEST: DiscardReason.REACTIVE_TEST,
    WastageReason.QUALITY_FAILURE: DiscardReason.QUALITY_FAILURE,
    WastageReason.LABELLING_ERROR: DiscardReason.OTHER,
    WastageReason.OTHER: DiscardReason.OTHER,
}

_LIVE_STATUSES = frozenset({ComponentStatus.QUARANTINED, ComponentStatus.AVAILABLE,
                            ComponentStatus.RESERVED, ComponentStatus.RETURN_QUARANTINE})


class WastageStore(ComponentRepository):
    """Wastage events and their analytics against one database."""

    def record(self, event_id: str, unit_id: str, reason: WastageReason, *,
               wasted_at: datetime, location_id: str | None = None,
               unit_cost_minor: int | None = None, notes: str = "",
               actor: str) -> WastageEvent:
        """Record one unit's loss, moving a live unit out of stock.

        Site defaults to the unit's shelf location and cost to the
        component default; both may be stated explicitly. An expiry
        loss before the unit's expiry, and any loss dated before
        the unit existed, are refused as inconsistent history.
        """
        with self._write(actor, wasted_at) as recorder:
            unit = self._fetch(unit_id)
            self._require_new("wastage_events", event_id, "duplicate_wastage_event")
            if self.event_for_unit(unit_id) is not None:
                block(f"unit {unit_id} already has a wastage event",
                      "duplicate_wastage_event")
            self._check_unit_loss(unit, reason, wasted_at)
            site = location_id if location_id is not None else unit.location_id
            if site is not None and not self._exists(
                    "SELECT 1 FROM storage_locations WHERE location_id = ?", (site,)):
                block(f"storage location {site} not found", "location_not_found")
            event = validate_wastage_event(WastageEvent(
                event_id, unit_id, unit.component_type, unit.blood_group, site,
                reason, wasted_at, recorder, unit.volume_ml,
                DEFAULT_UNIT_COST_MINOR[unit.component_type]
                if unit_cost_minor is None else unit_cost_minor, notes))
            self._insert("wastage_events", event)
            self._move_unit_out(unit, event)
            detail = (f"{unit_id} {reason.value} at {site or UNPLACED_SITE}"
                      f" cost {event.unit_cost_minor} minor")
            self._audit_event(recorder, "wastage.record", event.event_id, detail)
            self._audit_unit(recorder, "wastage.recorded", unit_id, detail)
        return event

    def _check_unit_loss(self, unit: ComponentUnit, reason: WastageReason,
                         wasted_at: datetime) -> None:
        if wasted_at < unit.created_at:
            block(f"{unit.unit_id} did not exist at {wasted_at.isoformat()}",
                  "wastage_before_creation")
        if unit.status not in _LIVE_STATUSES | {ComponentStatus.DISCARDED,
                                                ComponentStatus.EXPIRED}:
            block(f"unit {unit.unit_id} is {unit.status.value}, not wasted here",
                  "unit_not_wastable")
        if reason is WastageReason.EXPIRED and wasted_at < unit.expires_at:
            block(f"{unit.unit_id} expires {unit.expires_at.isoformat()},"
                  " so it cannot be expiry wastage yet", "unit_not_expired_yet")
        if unit.status is ComponentStatus.EXPIRED and reason is not WastageReason.EXPIRED:
            block(f"unit {unit.unit_id} expired; its reason is expired",
                  "wastage_reason_mismatch")

    def _move_unit_out(self, unit: ComponentUnit, event: WastageEvent) -> None:
        """Take a live unit out of stock; terminal units stay as found."""
        if unit.status not in _LIVE_STATUSES:
            return
        if event.reason is WastageReason.EXPIRED:
            moved = unit.transition_to(ComponentStatus.EXPIRED)
            changes: dict[str, object] = {"status": moved.status.value,
                                          "location_id": None}
        else:
            discard = _DISCARD_REASONS[event.reason]
            moved = unit.transition_to(ComponentStatus.DISCARDED, discard_reason=discard)
            changes = {"status": moved.status.value, "discard_reason": discard.value,
                       "location_id": None,
                       "notes": event.notes or unit.notes}
        self._update("component_units", unit.unit_id, changes)

    def event_for_unit(self, unit_id: str) -> WastageEvent | None:
        row = self._query_one("SELECT * FROM wastage_events WHERE unit_id = ?", (unit_id,))
        return from_row(WastageEvent, row) if row is not None else None

    def list_events(self, *, reason: WastageReason | None = None,
                    component_type: ComponentType | None = None,
                    limit: int = 100, offset: int = 0) -> tuple[WastageEvent, ...]:
        filters: dict[str, object] = {"reason": reason, "component_type": component_type}
        return self._page("wastage_events", filters, "wasted_at, event_id",
                          WastageEvent, limit=limit, offset=offset)
