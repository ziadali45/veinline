"""Persistence for inter-site stock transfers.

The store owns every unit move a transfer makes. Picking reserves the
chosen units where they sit (guarded ``available -> reserved``, the
same lock allocation uses, so a unit can never be promised twice);
dispatch moves them into a validated transport box; receipt moves
each unit to its reconciled destination -- available stock at the
receiving site, quarantine when damaged, unplaced and quarantined
when short, because a missing unit's location is honestly unknown
until it is found. Every location change writes the movement row the
placement area owns the shape of, and every step audits in the same
transaction.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime

from veinline import transfers as tr
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.failures import block, reject
from veinline.inventory_rows import UNIT_COLUMNS, Movement
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus, StorageLocation, band_within_spec
from veinline.placement import StockUnit, placement_refusal
from veinline.placement_store import PlacementStore
from veinline.records import from_row
from veinline.repository import Repository
from veinline.store import Store
from veinline.timeutil import format_datetime, utc_now
from veinline.validation import require_text

_INSERT_MOVEMENT = (
    "INSERT INTO component_movements (movement_id, unit_id, from_location_id,"
    " to_location_id, moved_at, actor, reason) VALUES (?, ?, ?, ?, ?, ?, ?)"
)

# Kinds that hold available stock for a site; boxes and quarantine
# stores are transit and segregation, never a transfer endpoint.
_SITE_KINDS = frozenset({
    LocationKind.REFRIGERATOR, LocationKind.FREEZER, LocationKind.PLATELET_INCUBATOR,
    LocationKind.ROOM_STORE,
})


class TransferStore(Repository):
    """Transfer requests, site targets, and suggestions over a Store."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._locations = LocationStore(store)
        self._placement = PlacementStore(store)

    def get_transfer(self, transfer_id: str) -> tr.TransferRequest:
        return self._get("transfer_requests", transfer_id, "transfer_not_found", tr.TransferRequest)

    def list_transfers(
        self, *, status: tr.TransferStatus | None = None, from_location_id: str | None = None,
        to_location_id: str | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[tr.TransferRequest, ...]:
        return self._page(
            "transfer_requests",
            {"status": status, "from_location_id": from_location_id,
             "to_location_id": to_location_id},
            "requested_at, transfer_id", tr.TransferRequest, limit=limit, offset=offset)

    def transfer_units(self, transfer_id: str) -> tuple[tr.TransferUnit, ...]:
        """Picked units in FEFO pick order, with their outcomes."""
        self.get_transfer(transfer_id)
        unit_rows = self._query(
            "SELECT tu.transfer_id, tu.unit_id, tu.outcome, tu.picked_at, tu.received_at,"
            " tu.notes FROM transfer_units tu JOIN component_units u ON u.unit_id = tu.unit_id"
            " WHERE tu.transfer_id = ? ORDER BY u.expires_at, tu.unit_id", (transfer_id,))
        return tuple(from_row(tr.TransferUnit, unit_row) for unit_row in unit_rows)

    def set_site_target(
        self, location_id: str, component_type: ComponentType, blood_group: BloodGroup,
        target_units: int, *, actor: str,
    ) -> tr.SiteStockTarget:
        checked = tr.validate_site_target(
            tr.SiteStockTarget(location_id, component_type, blood_group, target_units))
        with self._write(actor) as setter:
            site = self._locations.get_location(checked.location_id)
            self._require_site_kind(site)
            self._execute("INSERT INTO site_stock_targets (location_id, component_type,"
                          " blood_group,"
                " target_units) VALUES (?, ?, ?, ?) ON CONFLICT (location_id, component_type,"
                " blood_group) DO UPDATE SET target_units = excluded.target_units",
                (checked.location_id, component_type.value, blood_group.value,
                 checked.target_units))
            target_key = f"{checked.location_id}:{component_type.value}:{blood_group.value}"
            self._audit_event(setter, "transfer.target_set", target_key,
                              f"target {checked.target_units}")
        return checked

    def list_site_targets(
        self, *, location_id: str | None = None, limit: int = 1000, offset: int = 0
    ) -> tuple[tr.SiteStockTarget, ...]:
        return self._page("site_stock_targets", {"location_id": location_id},
                          "location_id, component_type, blood_group", tr.SiteStockTarget,
                          limit=limit, offset=offset)

    def suggestions(
        self, *, now: datetime, component_type: ComponentType | None = None,
        blood_group: BloodGroup | None = None,
    ) -> tuple[tr.TransferSuggestion, ...]:
        """Exact proposed moves between sites, from targets and stock.

        Only sites with a target for a cell take part: without a
        target there is no surplus to give or shortage to fill, the
        same unmanaged-cell rule the service-wide shortage report
        uses. Available means issuable at ``now`` (available status
        and not past expiry), counted where the unit physically sits.
        """
        conditions = ["1 = 1"]
        params: list[object] = [format_datetime(now)]
        if component_type is not None:
            conditions.append("t.component_type = ?")
            params.append(component_type.value)
        if blood_group is not None:
            conditions.append("t.blood_group = ?")
            params.append(blood_group.value)
        cell_rows = self._query(
            "SELECT t.location_id, t.component_type, t.blood_group, t.target_units,"
            " COUNT(u.unit_id) AS issuable FROM site_stock_targets t"
            " LEFT JOIN component_units u ON u.location_id = t.location_id"
            " AND u.component_type = t.component_type AND u.blood_group = t.blood_group"
            " AND u.status = 'available' AND u.expires_at > ?"
            f" WHERE {' AND '.join(conditions)}"
            " GROUP BY t.location_id, t.component_type, t.blood_group, t.target_units",
            tuple(params))
        cells = tuple(tr.SiteStockCell(tr.SiteStockTarget(
            location_id=str(cell_row["location_id"]),
            component_type=ComponentType.parse(str(cell_row["component_type"])),
            blood_group=BloodGroup.parse(str(cell_row["blood_group"])),
            target_units=int(cell_row["target_units"])),
            available=int(cell_row["issuable"])) for cell_row in cell_rows)
        return tr.suggest_transfers(cells)

    # -- shared guards -------------------------------------------------

    def _require_site_kind(self, location: StorageLocation) -> None:
        if location.kind not in _SITE_KINDS:
            block(f"{location.location_id} is a {location.kind.value}, not a stock site",
                  "not_a_transfer_site")

    def _require_active_site(self, location_id: str) -> StorageLocation:
        location = self._locations.get_location(location_id)
        self._require_site_kind(location)
        if location.status is not LocationStatus.ACTIVE:
            block(f"{location_id} is {location.status.value}; no transfers",
                  "location_not_active")
        return location

    def _require_capacity(self, location: StorageLocation, arriving: int) -> None:
        occupied = self._locations.stored_unit_count(location.location_id)
        if occupied + arriving > location.capacity_units:
            block(f"{location.location_id} holds {location.capacity_units}, "
                  f"{occupied} already inside; {arriving} arriving", "location_at_capacity")

    def _require_holdable(self, location: StorageLocation, component: ComponentType) -> None:
        refusal = placement_refusal(ComponentStatus.AVAILABLE, component, location)
        if refusal is not None:
            block(f"{location.location_id} cannot hold {component.value} stock", refusal)

    def _check_endpoints(self, request: tr.TransferRequest) -> None:
        """Both sites active; the destination must be able to hold stock."""
        self._require_active_site(request.from_location_id)
        destination = self._require_active_site(request.to_location_id)
        self._require_holdable(destination, request.component_type)

    def _transition(
        self, request: tr.TransferRequest, target: tr.TransferStatus, *, actor: str, action: str,
        detail: str, stamps: dict[str, object] | None = None,
    ) -> None:
        self._require_transition(request, target)
        changes: dict[str, object] = {"status": target.value, **(stamps or {})}
        self._update("transfer_requests", request.transfer_id, changes)
        self._audit_event(actor, action, request.transfer_id, detail)

    @contextmanager
    def _write_transfer(
        self, actor: str, transfer_id: str, at: datetime
    ) -> Iterator[tuple[str, tr.TransferRequest]]:
        """One audited transfer mutation, request re-read inside the write."""
        with self._write(actor, at=at) as who:
            yield who, self.get_transfer(transfer_id)

    def _require_transition(
        self, request: tr.TransferRequest, target: tr.TransferStatus
    ) -> None:
        refusal = tr.transfer_transition_refusal(request.status, target)
        if refusal is not None:
            block(f"{request.transfer_id}: {request.status.value} -> {target.value}", refusal)

    def _guarded_unit(
        self, unit_id: str, expected: ComponentStatus, changes: dict[str, object]
    ) -> None:
        """Move one unit only while it still holds the expected status."""
        moved = self._update_guarded("component_units", unit_id, changes,
                                     ("status", expected.value))
        if moved != 1:
            block(f"unit {unit_id} is no longer {expected.value}", "unit_state_changed")

    def _movement(
        self, unit_id: str, from_location_id: str | None, to_location_id: str | None, *,
        actor: str, at: datetime, reason: str,
    ) -> None:
        movement = Movement(movement_id=f"MV-{uuid.uuid4().hex}", unit_id=unit_id,
                            from_location_id=from_location_id, to_location_id=to_location_id,
                            moved_at=at, actor=actor, reason=reason)
        self._execute(_INSERT_MOVEMENT, (movement.movement_id, unit_id, from_location_id,
                                         to_location_id, format_datetime(at), actor, reason))

    # -- request lifecycle ---------------------------------------------

    def request_transfer(self, request: tr.TransferRequest, *, actor: str) -> tr.TransferRequest:
        """Record a new request; lifecycle fields always start clean."""
        with self._write(actor, at=request.requested_at) as requester:
            checked = tr.validate_transfer_request(replace(
                request, status=tr.TransferStatus.REQUESTED, requested_by=requester,
                approved_at=None, picked_at=None, dispatched_at=None, received_at=None,
                cancelled_at=None, box_location_id=None, cancel_reason=""))
            self._check_endpoints(checked)
            self._require_new("transfer_requests", checked.transfer_id, "duplicate_transfer")
            self._insert("transfer_requests", checked)
            self._audit_event(requester, "transfer.request", checked.transfer_id,
                              f"{checked.quantity} {checked.component_type.value} "
                              f"{checked.blood_group.value} {checked.from_location_id} -> "
                              f"{checked.to_location_id} ({checked.urgency.value})")
        return self.get_transfer(checked.transfer_id)

    def approve_transfer(self, transfer_id: str, *, actor: str,
                         at: datetime | None = None) -> tr.TransferRequest:
        approved_at = at or utc_now()
        with self._write_transfer(actor, transfer_id, approved_at) as (approver, request):
            self._check_endpoints(request)
            self._transition(request, tr.TransferStatus.APPROVED, actor=approver,
                             action="transfer.approve",
                             detail=f"{request.from_location_id} -> {request.to_location_id}",
                             stamps={"approved_at": format_datetime(approved_at)})
        return replace(request, status=tr.TransferStatus.APPROVED, approved_at=approved_at)

    def cancel_transfer(self, transfer_id: str, *, actor: str, reason: str,
                        at: datetime | None = None) -> tr.TransferRequest:
        cancelled_at = at or utc_now()
        why = require_text(reason, "cancel_reason")
        with self._write_transfer(actor, transfer_id, cancelled_at) as (canceller, request):
            released = 0
            if request.status is tr.TransferStatus.PICKED:
                released = self._release_picked(request)
            self._transition(request, tr.TransferStatus.CANCELLED, actor=canceller,
                             action="transfer.cancel",
                             detail=f"{why}; released {released} picked units",
                             stamps={"cancelled_at": format_datetime(cancelled_at),
                                     "cancel_reason": why})
        return replace(request, status=tr.TransferStatus.CANCELLED,
                       cancelled_at=cancelled_at, cancel_reason=why)

    def _release_picked(self, request: tr.TransferRequest) -> int:
        """Return picked units to available stock at the source site."""
        released = 0
        for picked in self.transfer_units(request.transfer_id):
            if picked.outcome is not tr.TransferUnitOutcome.PICKED:
                continue
            self._guarded_unit(picked.unit_id, ComponentStatus.RESERVED,
                               {"status": ComponentStatus.AVAILABLE.value})
            self._execute("UPDATE transfer_units SET outcome = ?"
                          " WHERE transfer_id = ? AND unit_id = ?",
                (tr.TransferUnitOutcome.RELEASED.value, request.transfer_id, picked.unit_id))
            released += 1
        return released

    def pick_transfer(
        self, transfer_id: str, *, actor: str, at: datetime | None = None,
        arrival_at: datetime, min_shelf_hours: int = tr.DEFAULT_MIN_SHELF_HOURS,
    ) -> tr.TransferRequest:
        """Reserve the FEFO units for an approved transfer at the source.

        Candidates are the source site's available units of the exact
        component and group; the domain selection applies the
        arrival shelf-life minimum and refuses a partial pick. Each
        chosen unit moves ``available -> reserved`` under guard, so a
        unit allocated to a hospital order in the meantime fails the
        whole pick instead of being promised twice.
        """
        picked_at = at or utc_now()
        if arrival_at < picked_at:
            reject("expected arrival is before the pick", "arrival_before_pick")
        with self._write_transfer(actor, transfer_id, picked_at) as (picker, request):
            self._require_transition(request, tr.TransferStatus.PICKED)
            self._check_endpoints(request)
            candidate_rows = self._query(
                f"SELECT {UNIT_COLUMNS} FROM component_units WHERE location_id = ?"
                " AND status = 'available' AND component_type = ? AND blood_group = ?"
                " ORDER BY expires_at, unit_id",
                (request.from_location_id, request.component_type.value,
                 request.blood_group.value))
            candidates = tuple(from_row(StockUnit, row) for row in candidate_rows)
            chosen = tr.select_transfer_units(candidates, quantity=request.quantity,
                                           arrival_at=arrival_at,
                                           min_shelf_hours=min_shelf_hours)
            for unit in chosen:
                self._guarded_unit(unit.unit_id, ComponentStatus.AVAILABLE,
                                   {"status": ComponentStatus.RESERVED.value})
                self._insert("transfer_units", tr.TransferUnit(
                    transfer_id=transfer_id, unit_id=unit.unit_id,
                    outcome=tr.TransferUnitOutcome.PICKED, picked_at=picked_at))
            self._transition(request, tr.TransferStatus.PICKED, actor=picker,
                             action="transfer.pick",
                             detail=", ".join(unit.unit_id for unit in chosen),
                             stamps={"picked_at": format_datetime(picked_at)})
        return replace(request, status=tr.TransferStatus.PICKED, picked_at=picked_at)

    def dispatch_transfer(
        self, transfer_id: str, box_location_id: str, *, actor: str,
        at: datetime | None = None, handed_to: str = "",
    ) -> tr.TransferRequest:
        """Move picked units into a validated transport box, in transit.

        The box is the same transport-box location shipments use: kind,
        active status, band containment for the component, and free
        capacity are all checked before any unit moves, and each unit
        keeps its reserved status so it cannot be allocated en route.
        """
        dispatched_at = at or utc_now()
        with self._write_transfer(actor, transfer_id, dispatched_at) as (dispatcher, request):
            self._require_transition(request, tr.TransferStatus.IN_TRANSIT)
            box = self._locations.get_location(box_location_id)
            if box.kind is not LocationKind.TRANSPORT_BOX:
                block(f"{box_location_id} is not a transport box", "not_a_transport_box")
            if box.status is not LocationStatus.ACTIVE:
                block(f"box {box_location_id} is {box.status.value}", "box_not_active")
            if not band_within_spec(box, request.component_type):
                block(f"box band {box.temp_min_celsius}..{box.temp_max_celsius} does not "
                      f"suit {request.component_type.value}", "band_not_contained")
            units = self.transfer_units(transfer_id)
            self._require_capacity(box, len(units))
            for picked_unit in units:
                self._guarded_unit(picked_unit.unit_id, ComponentStatus.RESERVED,
                                   {"location_id": box_location_id})
                self._movement(picked_unit.unit_id, request.from_location_id, box_location_id,
                               actor=dispatcher, at=dispatched_at,
                               reason=f"transfer {transfer_id} dispatch")
            detail = f"{len(units)} units in {box_location_id}"
            if handed_to.strip():
                detail += f" handed to {handed_to.strip()}"
            self._transition(request, tr.TransferStatus.IN_TRANSIT, actor=dispatcher,
                             action="transfer.dispatch", detail=detail,
                             stamps={"dispatched_at": format_datetime(dispatched_at),
                                     "box_location_id": box_location_id})
        return replace(request, status=tr.TransferStatus.IN_TRANSIT,
                       dispatched_at=dispatched_at, box_location_id=box_location_id)

    def receive_transfer(
        self, transfer_id: str, *, actor: str, received: tuple[str, ...] = (),
        damaged: tuple[str, ...] = (), short: tuple[str, ...] = (),
        at: datetime | None = None, into_location_id: str | None = None,
        quarantine_location_id: str | None = None,
    ) -> tuple[tr.TransferRequest, tr.ReceiptReconciliation]:
        """Reconcile an in-transit transfer unit by unit at destination.

        Received units become available stock at the destination site
        (or an explicit shelf there); damaged units go to quarantine
        for investigation and never re-enter stock from here; short
        units are quarantined unplaced, since their location is
        unknown until found. A unit that expired in transit cannot be
        received as usable stock: record it damaged (unusable on
        arrival) so the outcome stays explicit.
        """
        received_at = at or utc_now()
        with self._write_transfer(actor, transfer_id, received_at) as (receiver, request):
            if request.status is not tr.TransferStatus.IN_TRANSIT:
                refusal = tr.transfer_transition_refusal(request.status, tr.TransferStatus.RECEIVED)
                block(f"{transfer_id}: {request.status.value} -> received",
                      refusal or "transfer_transition_forbidden")
            if request.picked_at is None or request.dispatched_at is None:
                block(f"{transfer_id} has no pick/dispatch record to receive against",
                      "transfer_not_dispatched")
            tr.require_receipt_moments(request.picked_at, received_at)
            if received_at < request.dispatched_at:
                reject("receipt is before dispatch", "receipt_before_dispatch")
            picked_units = self.transfer_units(transfer_id)
            outcome = tr.reconcile_receipt(
                tuple(unit.unit_id for unit in picked_units),
                received=received, damaged=damaged, short=short)
            into = self._receipt_shelf(request, into_location_id, len(outcome.received))
            quarantine = self._receipt_quarantine(quarantine_location_id, len(outcome.damaged))
            self._check_received_expiry(outcome.received, received_at)
            destinations = (
                [(unit_id, ComponentStatus.AVAILABLE, into) for unit_id in outcome.received]
                + [(unit_id, ComponentStatus.QUARANTINED, quarantine)
                   for unit_id in outcome.damaged]
                + [(unit_id, ComponentStatus.QUARANTINED, None) for unit_id in outcome.short])
            outcome_by_unit = {unit_id: kind for kind, unit_ids in (
                (tr.TransferUnitOutcome.RECEIVED, outcome.received),
                (tr.TransferUnitOutcome.DAMAGED, outcome.damaged),
                (tr.TransferUnitOutcome.SHORT, outcome.short)) for unit_id in unit_ids}
            for unit_id, status, location_id in destinations:
                self._guarded_unit(unit_id, ComponentStatus.RESERVED,
                                   {"status": status.value, "location_id": location_id})
                self._movement(unit_id, request.box_location_id, location_id, actor=receiver,
                               at=received_at, reason=f"transfer {transfer_id} receipt")
                self._execute("UPDATE transfer_units SET outcome = ?, received_at = ?"
                    " WHERE transfer_id = ? AND unit_id = ?",
                    (outcome_by_unit[unit_id].value, format_datetime(received_at),
                     transfer_id, unit_id))
            detail = (f"received {len(outcome.received)}, damaged {len(outcome.damaged)}, "
                      f"short {len(outcome.short)} of {request.quantity}")
            self._transition(request, outcome.status, actor=receiver,
                             action="transfer.receive", detail=detail,
                             stamps={"received_at": format_datetime(received_at)})
        return replace(request, status=outcome.status, received_at=received_at), outcome

    def _receipt_shelf(
        self, request: tr.TransferRequest, into_location_id: str | None, arriving: int
    ) -> str:
        """Destination shelf for intact units, capacity included."""
        shelf_id = into_location_id or request.to_location_id
        shelf = self._require_active_site(shelf_id)
        self._require_holdable(shelf, request.component_type)
        self._require_capacity(shelf, arriving)
        return shelf_id

    def _receipt_quarantine(
        self, quarantine_location_id: str | None, damaged_count: int
    ) -> str | None:
        """Quarantine store for damaged units; required when any exist."""
        if damaged_count == 0:
            return quarantine_location_id
        if quarantine_location_id is None:
            block("damaged units need a quarantine location", "quarantine_location_required")
        store_location = self._locations.get_location(quarantine_location_id)
        if store_location.kind is not LocationKind.QUARANTINE_STORE:
            block(f"{quarantine_location_id} is not a quarantine store",
                  "not_a_quarantine_store")
        if store_location.status is not LocationStatus.ACTIVE:
            block(f"{quarantine_location_id} is {store_location.status.value}",
                  "location_not_active")
        self._require_capacity(store_location, damaged_count)
        return quarantine_location_id

    def _check_received_expiry(self, received: tuple[str, ...], at: datetime) -> None:
        expired = [unit_id for unit_id in received
                   if self._placement.get_unit(unit_id).expires_at <= at]
        if expired:
            block(f"units expired in transit, record as damaged: {', '.join(expired)}",
                  "received_unit_expired")
