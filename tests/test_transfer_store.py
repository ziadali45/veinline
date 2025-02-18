"""Transfer store: site targets, suggestions, request lifecycle."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from inventory_helpers import fridge
from transfer_helpers import approved, request, seed_sites, stock
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.location_store import LocationStore
from veinline.locations import LocationStatus
from veinline.store import Store
from veinline.transfer_store import TransferStore
from veinline.transfers import TransferStatus


def audit_actions(store: Store, transfer_id: str = "TR-1") -> list[str]:
    rows = store.query(
        "SELECT action FROM audit_log WHERE entity_type = 'transfer' AND entity_id = ?"
        " ORDER BY audit_id", (transfer_id,))
    return [str(row["action"]) for row in rows]


def test_site_target_set_update_and_list(store: Store) -> None:
    seed_sites(store)
    transfers = TransferStore(store)
    target = transfers.set_site_target("NORTH", ComponentType.RED_CELLS, BloodGroup.O_NEG, 4,
                                       actor=ACTOR)
    assert target.target_units == 4
    transfers.set_site_target("NORTH", ComponentType.RED_CELLS, BloodGroup.O_NEG, 6, actor=ACTOR)
    transfers.set_site_target("SOUTH", ComponentType.PLASMA, BloodGroup.AB_POS, 2, actor=ACTOR)
    listed = transfers.list_site_targets()
    assert [(item.location_id, item.component_type, item.target_units) for item in listed] == [
        ("NORTH", ComponentType.RED_CELLS, 6), ("SOUTH", ComponentType.PLASMA, 2)]
    assert [item.location_id for item in transfers.list_site_targets(location_id="SOUTH")] == [
        "SOUTH"]


def test_site_target_refuses_box_quarantine_and_missing_site(store: Store) -> None:
    seed_sites(store)
    transfers = TransferStore(store)
    refused("not_a_transfer_site", lambda: transfers.set_site_target(
        "BOX-1", ComponentType.RED_CELLS, BloodGroup.O_NEG, 1, actor=ACTOR))
    refused("not_a_transfer_site", lambda: transfers.set_site_target(
        "QUAR-1", ComponentType.RED_CELLS, BloodGroup.O_NEG, 1, actor=ACTOR))
    refused("location_not_found", lambda: transfers.set_site_target(
        "NOWHERE", ComponentType.RED_CELLS, BloodGroup.O_NEG, 1, actor=ACTOR))


def test_suggestions_from_targets_and_issuable_stock(store: Store) -> None:
    seed_sites(store)
    for index in range(5):
        stock(store, f"U-{index}", days=10 + index)
    stock(store, "U-OLD", days=-1)  # past expiry: not issuable, never surplus
    stock(store, "S-1", "SOUTH", days=10)
    transfers = TransferStore(store)
    transfers.set_site_target("NORTH", ComponentType.RED_CELLS, BloodGroup.O_NEG, 2, actor=ACTOR)
    transfers.set_site_target("SOUTH", ComponentType.RED_CELLS, BloodGroup.O_NEG, 4, actor=ACTOR)
    suggestions = transfers.suggestions(now=NOW)
    assert len(suggestions) == 1
    move = suggestions[0]
    assert (move.from_location_id, move.to_location_id, move.quantity) == ("NORTH", "SOUTH", 3)
    assert (move.from_available, move.to_available) == (5, 1)
    assert transfers.suggestions(now=NOW, component_type=ComponentType.PLASMA) == ()
    assert transfers.suggestions(now=NOW, blood_group=BloodGroup.A_POS) == ()
    filtered = transfers.suggestions(now=NOW, component_type=ComponentType.RED_CELLS,
                                     blood_group=BloodGroup.O_NEG)
    assert [item.quantity for item in filtered] == [3]


def test_suggestions_ignore_untargeted_sites(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1")
    stock(store, "U-2")
    transfers = TransferStore(store)
    transfers.set_site_target("SOUTH", ComponentType.RED_CELLS, BloodGroup.O_NEG, 4, actor=ACTOR)
    assert transfers.suggestions(now=NOW) == ()


def test_request_records_exact_fields_and_audit(store: Store) -> None:
    seed_sites(store)
    created = request(store, quantity=3)
    assert created.status is TransferStatus.REQUESTED
    assert created.requested_by == ACTOR and created.requested_at == NOW
    assert created.approved_at is None and created.box_location_id is None
    assert audit_actions(store) == ["transfer.request"]
    assert TransferStore(store).get_transfer("TR-1") == created
    assert TransferStore(store).transfer_units("TR-1") == ()


def test_request_refuses_duplicate_missing_and_non_site_endpoints(store: Store) -> None:
    seed_sites(store)
    request(store)
    refused("duplicate_transfer", lambda: request(store))
    refused("location_not_found", lambda: request(store, "TR-2", from_location="NOWHERE"))
    refused("not_a_transfer_site", lambda: request(store, "TR-3", to_location="BOX-1"))
    refused("not_a_transfer_site", lambda: request(store, "TR-4", from_location="QUAR-1"))
    refused("transfer_not_found", lambda: TransferStore(store).get_transfer("TR-404"))


def test_request_refuses_destination_that_cannot_hold_component(store: Store) -> None:
    seed_sites(store)
    fridge(store, "WARM", capacity=5)
    # Plasma needs a freezer band; a refrigerator destination refuses.
    refused("band_not_contained",
            lambda: request(store, component=ComponentType.PLASMA, to_location="WARM"))


def test_request_refuses_inactive_endpoint(store: Store) -> None:
    seed_sites(store)
    LocationStore(store).transition_location("SOUTH", LocationStatus.MAINTENANCE, actor=ACTOR)
    refused("location_not_active", lambda: request(store))


def test_approve_stamps_and_audits_then_refuses_repeat(store: Store) -> None:
    seed_sites(store)
    request(store)
    approved_request = TransferStore(store).approve_transfer(
        "TR-1", actor="lead-1", at=NOW + timedelta(hours=2))
    assert approved_request.status is TransferStatus.APPROVED
    assert approved_request.approved_at == NOW + timedelta(hours=2)
    assert audit_actions(store) == ["transfer.request", "transfer.approve"]
    refused("transfer_status_unchanged", lambda: TransferStore(store).approve_transfer(
        "TR-1", actor=ACTOR, at=NOW))


def test_approve_rechecks_endpoints(store: Store) -> None:
    seed_sites(store)
    request(store)
    LocationStore(store).transition_location("NORTH", LocationStatus.MAINTENANCE, actor=ACTOR)
    refused("location_not_active", lambda: TransferStore(store).approve_transfer(
        "TR-1", actor=ACTOR, at=NOW))


def test_cancel_requested_and_approved_with_reason(store: Store) -> None:
    seed_sites(store)
    request(store)
    cancelled = TransferStore(store).cancel_transfer(
        "TR-1", actor=ACTOR, reason="  south recovered  ", at=NOW + timedelta(hours=1))
    assert cancelled.status is TransferStatus.CANCELLED
    assert cancelled.cancel_reason == "south recovered"
    assert cancelled.cancelled_at == NOW + timedelta(hours=1)
    assert audit_actions(store) == ["transfer.request", "transfer.cancel"]
    approved(store, "TR-2")
    assert TransferStore(store).cancel_transfer(
        "TR-2", actor=ACTOR, reason="no courier", at=NOW).status is TransferStatus.CANCELLED
    refused("transfer_status_unchanged", lambda: TransferStore(store).cancel_transfer(
        "TR-1", actor=ACTOR, reason="again", at=NOW))


def test_cancel_requires_reason_and_actor(store: Store) -> None:
    seed_sites(store)
    request(store)
    refused("blank_cancel_reason", lambda: TransferStore(store).cancel_transfer(
        "TR-1", actor=ACTOR, reason=" ", at=NOW))
    refused("blank_actor", lambda: TransferStore(store).cancel_transfer(
        "TR-1", actor=" ", reason="x", at=NOW))


def test_list_transfers_filters(store: Store) -> None:
    seed_sites(store)
    request(store, "TR-1")
    approved(store, "TR-2")
    request(store, "TR-3", from_location="SOUTH", to_location="NORTH")
    transfers = TransferStore(store)
    assert [item.transfer_id for item in transfers.list_transfers()] == ["TR-1", "TR-2", "TR-3"]
    assert [item.transfer_id for item in transfers.list_transfers(
        status=TransferStatus.APPROVED)] == ["TR-2"]
    assert [item.transfer_id for item in transfers.list_transfers(
        from_location_id="SOUTH")] == ["TR-3"]
    assert [item.transfer_id for item in transfers.list_transfers(
        to_location_id="SOUTH", limit=1, offset=1)] == ["TR-2"]


def test_stock_helper_units_are_available_at_site(store: Store) -> None:
    seed_sites(store)
    stock(store, "U-1")
    row = store.query_one("SELECT status, location_id FROM component_units WHERE unit_id = 'U-1'")
    assert row is not None
    assert (row["status"], row["location_id"]) == (ComponentStatus.AVAILABLE.value, "NORTH")
