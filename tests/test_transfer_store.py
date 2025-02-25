"""Transfer store: site targets, suggestions, request lifecycle."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from inventory_helpers import fridge
from transfer_helpers import approved, request, set_location_status, set_target, stock
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.locations import LocationStatus
from veinline.store import Store
from veinline.transfer_store import TransferStore
from veinline.transfers import TransferRequest, TransferStatus

pytest_plugins = ["transfer_helpers"]

def audit_actions(store: Store, transfer_id: str = "TR-1") -> list[str]:
    rows = store.query("SELECT action FROM audit_log WHERE entity_type = 'transfer'"
                       " AND entity_id = ? ORDER BY audit_id", (transfer_id,))
    return [str(row["action"]) for row in rows]


def test_site_target_set_update_and_list(seeded: Store) -> None:
    target = TransferStore(seeded).set_site_target(
        "NORTH", ComponentType.RED_CELLS, BloodGroup.O_NEG, 4, actor=ACTOR)
    assert target.target_units == 4
    set_target(seeded, "NORTH", 6)
    set_target(seeded, "SOUTH", 2, component_type=ComponentType.PLASMA, group=BloodGroup.AB_POS)
    listed = TransferStore(seeded).list_site_targets()
    assert [(item.location_id, item.component_type, item.target_units) for item in listed] == [
        ("NORTH", ComponentType.RED_CELLS, 6), ("SOUTH", ComponentType.PLASMA, 2)]
    south = TransferStore(seeded).list_site_targets(location_id="SOUTH")
    assert [item.location_id for item in south] == ["SOUTH"]


def test_site_target_refuses_box_quarantine_and_missing_site(seeded: Store) -> None:
    refused("not_a_transfer_site", lambda: TransferStore(seeded).set_site_target(
        "BOX-1", ComponentType.RED_CELLS, BloodGroup.O_NEG, 1, actor=ACTOR))
    refused("not_a_transfer_site", lambda: TransferStore(seeded).set_site_target(
        "QUAR-1", ComponentType.RED_CELLS, BloodGroup.O_NEG, 1, actor=ACTOR))
    refused("location_not_found", lambda: TransferStore(seeded).set_site_target(
        "NOWHERE", ComponentType.RED_CELLS, BloodGroup.O_NEG, 1, actor=ACTOR))


def test_suggestions_from_targets_and_issuable_stock(seeded: Store) -> None:
    for index in range(5):
        stock(seeded, f"U-{index}", days=10 + index)
    stock(seeded, "U-OLD", days=-1)  # past expiry: not issuable, never surplus
    stock(seeded, "S-1", "SOUTH", days=10)
    set_target(seeded, "NORTH", 2)
    set_target(seeded, "SOUTH", 4)
    suggestions = TransferStore(seeded).suggestions(now=NOW)
    assert len(suggestions) == 1
    move = suggestions[0]
    assert (move.from_location_id, move.to_location_id, move.quantity) == ("NORTH", "SOUTH", 3)
    assert (move.from_available, move.to_available) == (5, 1)
    assert TransferStore(seeded).suggestions(now=NOW, component_type=ComponentType.PLASMA) == ()
    assert TransferStore(seeded).suggestions(now=NOW, blood_group=BloodGroup.A_POS) == ()
    filtered = TransferStore(seeded).suggestions(now=NOW, component_type=ComponentType.RED_CELLS,
                                     blood_group=BloodGroup.O_NEG)
    assert [item.quantity for item in filtered] == [3]


def test_suggestions_ignore_untargeted_sites(seeded: Store) -> None:
    stock(seeded, "U-1")
    stock(seeded, "U-2")
    set_target(seeded, "SOUTH", 5)
    assert TransferStore(seeded).suggestions(now=NOW) == ()


def test_request_records_exact_fields_and_audit(seeded: Store) -> None:
    created = request(seeded, quantity=3)
    assert created.status is TransferStatus.REQUESTED
    assert created.requested_by == ACTOR and created.requested_at == NOW
    assert created.approved_at is None and created.box_location_id is None
    assert audit_actions(seeded) == ["transfer.request"]
    assert TransferStore(seeded).get_transfer("TR-1") == created
    assert TransferStore(seeded).transfer_units("TR-1") == ()


def test_request_refuses_duplicate_missing_and_non_site_endpoints(seeded: Store) -> None:
    request(seeded)
    refused("duplicate_transfer", lambda: request(seeded))
    refused("location_not_found", lambda: request(seeded, "TR-2", from_location="NOWHERE"))
    refused("not_a_transfer_site", lambda: request(seeded, "TR-3", to_location="BOX-1"))
    refused("not_a_transfer_site", lambda: request(seeded, "TR-4", from_location="QUAR-1"))
    refused("transfer_not_found", lambda: TransferStore(seeded).get_transfer("TR-404"))


def test_request_refuses_destination_that_cannot_hold_component(seeded: Store) -> None:
    fridge(seeded, "WARM", capacity=5)
    # Plasma needs a freezer band; a refrigerator destination refuses.
    refused("band_not_contained",
            lambda: request(seeded, component_type=ComponentType.PLASMA, to_location="WARM"))


def test_request_refuses_inactive_endpoint(seeded: Store) -> None:
    set_location_status(seeded, "SOUTH", LocationStatus.MAINTENANCE)
    refused("location_not_active", lambda: request(seeded))


def test_approve_stamps_and_audits_then_refuses_repeat(
        seeded: Store, requested: TransferRequest) -> None:
    approved_request = TransferStore(seeded).approve_transfer(
        "TR-1", actor="lead-1", at=NOW + timedelta(hours=2))
    assert approved_request.status is TransferStatus.APPROVED
    assert approved_request.approved_at == NOW + timedelta(hours=2)
    assert audit_actions(seeded) == ["transfer.request", "transfer.approve"]
    refused("transfer_status_unchanged", lambda: TransferStore(seeded).approve_transfer(
        "TR-1", actor=ACTOR, at=NOW))


def test_approve_rechecks_endpoints(seeded: Store, requested: TransferRequest) -> None:
    set_location_status(seeded, "NORTH", LocationStatus.MAINTENANCE)
    refused("location_not_active", lambda: TransferStore(seeded).approve_transfer(
        "TR-1", actor=ACTOR, at=NOW))


def test_cancel_requested_and_approved_with_reason(
        seeded: Store, requested: TransferRequest) -> None:
    cancelled = TransferStore(seeded).cancel_transfer(
        "TR-1", actor=ACTOR, reason="  south recovered  ", at=NOW + timedelta(hours=1))
    assert cancelled.status is TransferStatus.CANCELLED
    assert cancelled.cancel_reason == "south recovered"
    assert cancelled.cancelled_at == NOW + timedelta(hours=1)
    assert audit_actions(seeded) == ["transfer.request", "transfer.cancel"]
    approved(seeded, "TR-2")
    assert TransferStore(seeded).cancel_transfer(
        "TR-2", actor=ACTOR, reason="no courier", at=NOW).status is TransferStatus.CANCELLED
    refused("transfer_status_unchanged", lambda: TransferStore(seeded).cancel_transfer(
        "TR-1", actor=ACTOR, reason="again", at=NOW))


def test_cancel_requires_reason_and_actor(seeded: Store, requested: TransferRequest) -> None:
    refused("blank_cancel_reason", lambda: TransferStore(seeded).cancel_transfer(
        "TR-1", actor=ACTOR, reason=" ", at=NOW))
    refused("blank_actor", lambda: TransferStore(seeded).cancel_transfer(
        "TR-1", actor=" ", reason="x", at=NOW))


def test_list_transfers_filters(seeded: Store) -> None:
    listing = TransferStore(seeded)
    request(seeded, "TR-1")
    approved(seeded, "TR-2")
    request(seeded, "TR-3", from_location="SOUTH", to_location="NORTH")
    assert [item.transfer_id for item in listing.list_transfers()] == [
        "TR-1", "TR-2", "TR-3"]
    assert [item.transfer_id for item in listing.list_transfers(
        status=TransferStatus.APPROVED)] == ["TR-2"]
    assert [item.transfer_id for item in listing.list_transfers(
        from_location_id="SOUTH")] == ["TR-3"]
    assert [item.transfer_id for item in listing.list_transfers(
        to_location_id="SOUTH", limit=1, offset=1)] == ["TR-2"]


def test_stock_helper_units_are_available_at_site(seeded: Store) -> None:
    stock(seeded, "U-1", days=15)
    row = seeded.query_one("SELECT status, location_id FROM component_units WHERE unit_id = 'U-1'")
    assert row is not None
    assert (row["status"], row["location_id"]) == (ComponentStatus.AVAILABLE.value, "NORTH")
