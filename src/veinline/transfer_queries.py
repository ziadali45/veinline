"""Transfer queries, site targets, suggestions, and guards.

Split from veinline.transfer_store; TransferStore composes this
mixin, so callers see one store."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from veinline import transfers as tr
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.failures import block, block_if
from veinline.inventory_rows import Movement
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus, StorageLocation
from veinline.placement import placement_refusal
from veinline.repository import Repository
from veinline.timeutil import format_datetime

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



class TransferQueryMixin(Repository):
    """Methods split from TransferStore; composed by it."""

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
        return self._query_records(tr.TransferUnit,
            "SELECT tu.transfer_id, tu.unit_id, tu.outcome, tu.picked_at, tu.received_at,"
            " tu.notes FROM transfer_units tu JOIN component_units u ON u.unit_id = tu.unit_id"
            " WHERE tu.transfer_id = ? ORDER BY u.expires_at, tu.unit_id", (transfer_id,))

    def set_site_target(
        self, location_id: str, component_type: ComponentType, blood_group: BloodGroup,
        target_units: int, *, actor: str,
    ) -> tr.SiteStockTarget:
        checked = tr.validate_site_target(
            tr.SiteStockTarget(location_id, component_type, blood_group, target_units))
        with self._write(actor) as setter:
            site = LocationStore(self._store).get_location(checked.location_id)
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
        location = LocationStore(self._store).get_location(location_id)
        self._require_site_kind(location)
        if location.status is not LocationStatus.ACTIVE:
            block(f"{location_id} is {location.status.value}; no transfers",
                  "location_not_active")
        return location

    def _require_capacity(self, location: StorageLocation, arriving: int) -> None:
        occupied = LocationStore(self._store).stored_unit_count(location.location_id)
        if occupied + arriving > location.capacity_units:
            block(f"{location.location_id} holds {location.capacity_units}, "
                  f"{occupied} already inside; {arriving} arriving", "location_at_capacity")

    def _require_holdable(self, location: StorageLocation, component: ComponentType) -> None:
        refusal = placement_refusal(ComponentStatus.AVAILABLE, component, location)
        block_if(refusal, f"{location.location_id} cannot hold {component.value} stock")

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
        block_if(refusal, f"{request.transfer_id}: {request.status.value} -> {target.value}")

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
